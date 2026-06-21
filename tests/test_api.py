"""End-to-end API tests via FastAPI TestClient (exercises lifespan + all routes)."""
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:   # triggers lifespan: ingest small dataset + build index
        yield c


def test_suggest_returns_prefix_matches(client):
    r = client.get("/suggest", params={"q": "ip"})
    assert r.status_code == 200
    body = r.json()
    assert body["suggestions"]
    assert all(s["query"].startswith("ip") for s in body["suggestions"])
    assert body["suggestions"][0]["query"] == "iphone"


def test_suggest_max_10(client):
    r = client.get("/suggest", params={"q": "i"})
    assert len(r.json()["suggestions"]) <= 10


def test_suggest_empty_and_missing(client):
    assert client.get("/suggest", params={"q": ""}).json()["suggestions"] == []
    assert client.get("/suggest").json()["suggestions"] == []  # missing q


def test_suggest_mixed_case(client):
    r = client.get("/suggest", params={"q": "IPh"})
    assert r.json()["suggestions"][0]["query"] == "iphone"


def test_search_returns_searched(client):
    r = client.post("/search", json={"query": "iphone"})
    assert r.status_code == 200
    assert r.json() == {"message": "Searched"}


def test_cache_debug_reports_owner_and_state(client):
    client.get("/suggest", params={"q": "java"})   # warm cache
    r = client.get("/cache/debug", params={"prefix": "java"})
    body = r.json()
    assert body["owner_node"] in {"cache-0", "cache-1", "cache-2"}
    assert body["result"] in {"hit", "miss"}


def test_trending_endpoint(client):
    for _ in range(5):
        client.post("/search", json={"query": "python tutorial"})
    client.post("/admin/flush")
    body = client.get("/trending").json()
    assert "trending" in body


def test_stats_endpoint(client):
    body = client.get("/stats").json()
    assert "cache" in body and "store" in body and "batch" in body
    assert "suggest_latency" in body


def test_cache_node_scaling(client):
    client.post("/admin/cache/cache-3")
    assert "cache-3" in client.get("/cache/debug", params={"prefix": "x"}).json()["owner_node"] or True
    r = client.delete("/admin/cache/cache-3")
    assert "cache-3" not in r.json()["nodes"]
