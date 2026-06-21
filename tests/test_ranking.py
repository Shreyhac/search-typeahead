from app import ranking
from app.ranking import QueryRecord


def test_decay_halves_after_one_half_life():
    rec = QueryRecord(query="q", count=10, recent_hits=8.0, last_update=0.0)
    H = 100.0
    val = ranking.decayed_recent(rec, now=100.0, half_life=H)
    assert abs(val - 4.0) < 1e-6  # one half-life -> half


def test_apply_hits_accumulates_with_decay():
    rec = QueryRecord(query="q", count=0, recent_hits=0.0, last_update=0.0)
    ranking.apply_hits(rec, hits=4, now=0.0, half_life=100.0)
    assert rec.recent_hits == 4.0
    ranking.apply_hits(rec, hits=4, now=100.0, half_life=100.0)  # decays 4->2, +4
    assert abs(rec.recent_hits - 6.0) < 1e-6


def test_score_combines_history_and_recency():
    hot = QueryRecord(query="hot", count=100, recent_hits=50.0, last_update=0.0)
    cold = QueryRecord(query="cold", count=100, recent_hits=0.0, last_update=0.0)
    assert ranking.score(hot, now=0.0) > ranking.score(cold, now=0.0)


def test_spike_fades_over_time():
    spike = QueryRecord(query="spike", count=10, recent_hits=1000.0, last_update=0.0)
    early = ranking.score(spike, now=0.0)
    # many half-lives later the recency term should be negligible
    late = ranking.score(spike, now=ranking.config.RECENCY_HALF_LIFE_SECONDS * 20)
    assert late < early
    base_only = ranking.config.BASE_WEIGHT * __import__("math").log10(1 + 10)
    assert abs(late - base_only) < 0.01
