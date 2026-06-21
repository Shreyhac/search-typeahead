"""Integration tests for the orchestration layer (cache-aside + batch + trending)."""
from app import config
from app.cache import CacheCluster
from app.service import TypeaheadService
from tests.conftest import SMALL_DATASET


def build_service(tmp_store):
    tmp_store.bulk_upsert(SMALL_DATASET)
    cache = CacheCluster(["c0", "c1", "c2"], vnodes=100, ttl=config.CACHE_TTL_SECONDS,
                         capacity_per_node=1000)
    svc = TypeaheadService(tmp_store, cache)
    svc.load_index()
    return svc


def test_suggest_basic_sorted_by_count(tmp_store):
    svc = build_service(tmp_store)
    res = svc.suggest("ip")
    qs = [s["query"] for s in res["suggestions"]]
    assert qs[0] == "iphone"               # highest count under "ip"
    assert all(q.startswith("ip") for q in qs)
    assert res["source"] == "store"        # first call is a miss


def test_suggest_uses_cache_on_second_call(tmp_store):
    svc = build_service(tmp_store)
    assert svc.suggest("ip")["source"] == "store"
    assert svc.suggest("ip")["source"] == "cache"


def test_case_insensitive_and_whitespace(tmp_store):
    svc = build_service(tmp_store)
    a = svc.suggest("  IPHONE ")
    assert a["prefix"] == "iphone"
    assert a["suggestions"][0]["query"] == "iphone"


def test_empty_prefix_graceful(tmp_store):
    svc = build_service(tmp_store)
    assert svc.suggest("")["suggestions"] == []


def test_no_match_graceful(tmp_store):
    svc = build_service(tmp_store)
    assert svc.suggest("zzzzz")["suggestions"] == []


def test_search_updates_count_after_flush(tmp_store):
    svc = build_service(tmp_store)
    before = {q: c for q, c, _ in tmp_store.all_rows()}
    for _ in range(5):
        svc.search("ipad")
    svc.batch.flush()  # deterministic flush
    after = {q: c for q, c, _ in tmp_store.all_rows()}
    assert after["ipad"] == before["ipad"] + 5


def test_search_invalidates_cache(tmp_store):
    svc = build_service(tmp_store)
    svc.suggest("ip")                       # populate cache
    assert svc.suggest("ip")["source"] == "cache"
    svc.search("ipad")
    svc.batch.flush()                       # invalidates prefixes of "ipad"
    assert svc.suggest("ip")["source"] == "store"  # cache was invalidated


def test_trending_reflects_recent_searches(tmp_store):
    svc = build_service(tmp_store)
    for _ in range(10):
        svc.search("java tutorial")
    svc.batch.flush()
    trending = svc.trending(5)
    assert trending and trending[0]["query"] == "java tutorial"


def test_brand_new_query_inserted_and_suggested(tmp_store):
    """§4.2: a query not in the dataset must be inserted on search and then appear
    in suggestions (the insert path, not just the increment path)."""
    svc = build_service(tmp_store)
    NEW = "quantum computing course"
    # precondition: it does not exist yet
    assert svc.suggest("quantum")["suggestions"] == []
    assert "quantum computing course" not in {q for q, _, _ in tmp_store.all_rows()}

    svc.search(NEW)          # insert path
    svc.batch.flush()        # deterministic flush

    # now present in the durable store with an initial count of 1
    rows = {q: c for q, c, _ in tmp_store.all_rows()}
    assert rows.get(NEW) == 1
    # ...and surfaced by the suggestion API (cache was invalidated for the prefix)
    sugg = svc.suggest("quantum")["suggestions"]
    assert any(s["query"] == NEW for s in sugg)


def test_index_matches_store_after_many_ops(tmp_store):
    """The in-memory trie must never drift from the SQLite source of truth."""
    svc = build_service(tmp_store)
    import random
    rng = random.Random(7)
    pool = ["iphone", "ipad", "python", "macbook", "brand new term", "another new one"]
    for _ in range(500):
        svc.search(rng.choice(pool))
    svc.batch.flush()

    db_counts = {q: c for q, c, _ in tmp_store.all_rows()}
    # every query the trie can suggest must report the same count the DB holds
    for q in pool:
        # find it via its own prefix
        results = svc.suggest(q[:3], mode="basic")["suggestions"]
        for s in results:
            if s["query"] in db_counts:
                assert s["count"] == db_counts[s["query"]], f"drift on {s['query']}"
    # and the record table agrees with the store for the searched queries
    for q in pool:
        if q in db_counts:
            assert svc.records[q].count == db_counts[q]


def test_trending_ranking_differs_from_basic(tmp_store):
    svc = build_service(tmp_store)
    # "iphone case" has a low all-time count; make it spike recently
    for _ in range(200):
        svc.search("iphone case")
    svc.batch.flush()
    basic = [s["query"] for s in svc.suggest("iphone", mode="basic")["suggestions"]]
    trending = [s["query"] for s in svc.suggest("iphone", mode="trending")["suggestions"]]
    # basic still ranks by all-time count (iphone first); trending lifts the spike
    assert basic[0] == "iphone"
    assert trending.index("iphone case") < basic.index("iphone case")
