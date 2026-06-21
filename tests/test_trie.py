from app.trie import Trie


def build():
    t = Trie(candidate_pool=50)
    for q, c in [
        ("iphone", 100), ("iphone 15", 85), ("iphone charger", 60),
        ("ipad", 70), ("java", 40), ("javascript", 90),
    ]:
        t.upsert(q, c)
    return t


def test_prefix_match_sorted_by_count():
    t = build()
    res = t.suggest("ip", 10)
    queries = [r["query"] for r in res]
    # counts: iphone=100, iphone 15=85, ipad=70, iphone charger=60
    assert queries == ["iphone", "iphone 15", "ipad", "iphone charger"]


def test_only_matching_prefix_returned():
    t = build()
    assert all(r["query"].startswith("iphone") for r in t.suggest("iphone", 10))


def test_no_match_returns_empty():
    assert build().suggest("zzz", 10) == []


def test_empty_prefix_returns_empty():
    assert build().suggest("", 10) == []


def test_limit_respected():
    t = Trie()
    for i in range(20):
        t.upsert(f"test{i:02d}", 100 - i)
    assert len(t.suggest("test", 5)) == 5


def test_count_update_reorders():
    t = build()
    assert t.suggest("ip", 1)[0]["query"] == "iphone"
    t.upsert("ipad", 200)  # ipad now most popular under "ip"
    assert t.suggest("ip", 1)[0]["query"] == "ipad"


def test_scorer_reranks():
    t = build()
    # custom scorer that prefers shorter queries regardless of count
    res = t.suggest("ip", 10, scorer=lambda q: -len(q))
    assert res[0]["query"] == "ipad"  # shortest under "ip"
    assert "score" in res[0]
