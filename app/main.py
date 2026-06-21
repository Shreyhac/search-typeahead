"""
FastAPI application: HTTP surface for the Search Typeahead system.

Endpoints (section 5 + extras):
  GET  /suggest?q=<prefix>&mode=basic|trending   -> up to 10 suggestions
  POST /search    {"query": "..."}               -> {"message": "Searched"} + buffer the count
  GET  /trending?k=10                            -> recency-ranked hot queries
  GET  /cache/debug?prefix=<p>&mode=...          -> owning cache node + hit/miss
  GET  /stats                                    -> cache hit rate, DB r/w, batch + latency
  POST /admin/flush                              -> force a batch flush (demo)
  POST /admin/cache/{node}  / DELETE             -> add/remove a cache node (consistent-hash demo)
  GET  /                                         -> the search UI
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config
from .cache import CacheCluster
from .ingest import load_csv
from .metrics import LatencyMeter
from .service import TypeaheadService
from .store import Store

suggest_latency = LatencyMeter()


def build_service() -> TypeaheadService:
    store = Store(config.DB_PATH)
    # First run: if the DB is empty but a dataset CSV exists, ingest it automatically.
    if store.count_rows() == 0 and config.DATASET_PATH.exists():
        n = load_csv(store, config.DATASET_PATH)
        print(f"[startup] ingested {n} rows from {config.DATASET_PATH}")
    cache = CacheCluster(
        node_names=config.CACHE_NODES,
        vnodes=config.CACHE_VNODES,
        ttl=config.CACHE_TTL_SECONDS,
        capacity_per_node=config.CACHE_CAPACITY_PER_NODE,
        urls=config.redis_urls_by_node(),
    )
    cache.connect_check()  # fail fast with a clear message if the Redis nodes aren't up
    service = TypeaheadService(store, cache)
    service.load_index()
    return service


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.service = build_service()
    app.state.service.start()
    print(f"[startup] index ready: {app.state.service.trie.num_queries} queries, "
          f"cache nodes={config.CACHE_NODES}")
    yield
    app.state.service.shutdown()


app = FastAPI(title="Search Typeahead", lifespan=lifespan)


class SearchBody(BaseModel):
    query: str


def svc() -> TypeaheadService:
    return app.state.service


@app.get("/suggest")
def suggest(q: str = Query(default=""), mode: str = Query(default="basic")):
    start = time.perf_counter()
    result = svc().suggest(q, mode=mode)
    suggest_latency.record((time.perf_counter() - start) * 1000.0)
    return result


@app.post("/search")
def search(body: SearchBody):
    return svc().search(body.query)


@app.get("/trending")
def trending(k: int = Query(default=config.TRENDING_SIZE, ge=1, le=50)):
    return {"trending": svc().trending(k)}


@app.get("/cache/debug")
def cache_debug(prefix: str = Query(default=""), mode: str = Query(default="basic")):
    return svc().cache_debug(prefix, mode=mode)


@app.get("/stats")
def stats():
    data = svc().stats()
    data["suggest_latency"] = suggest_latency.percentiles()
    return data


@app.post("/admin/flush")
def admin_flush():
    rows = svc().batch.flush()
    return {"flushed_rows": rows}


@app.post("/admin/cache/{node}")
def add_cache_node(node: str, url: str = Query(default="")):
    # A new Redis-backed node needs a reachable URL (e.g. a 4th container on :6382).
    # The offline `make demo-hash` proves the remap math without a live server.
    try:
        svc().cache.add_node(node, config.CACHE_CAPACITY_PER_NODE, url=url)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"nodes": svc().cache.ring.nodes}


@app.delete("/admin/cache/{node}")
def remove_cache_node(node: str):
    svc().cache.remove_node(node)
    return {"nodes": svc().cache.ring.nodes}


# --- static UI -------------------------------------------------------------
STATIC_DIR = config.STATIC_DIR
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index():
    index_html = STATIC_DIR / "index.html"
    if index_html.exists():
        return FileResponse(str(index_html))
    return JSONResponse({"message": "UI not found; API is running."})
