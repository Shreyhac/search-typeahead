PY=./.venv/bin/python
PIP=./.venv/bin/pip
PORT?=8000

.PHONY: setup dataset ingest run test bench demo-hash demo-crash redis-up redis-down redis-up-local redis-down-local clean

setup:            ## create venv + install deps
	python3 -m venv .venv
	$(PIP) install -q --upgrade pip
	$(PIP) install -q -r requirements.txt

dataset:          ## generate the 120k synthetic dataset
	$(PY) data/generate_dataset.py --n 120000 --out data/dataset.csv --seed 42

ingest:           ## load dataset.csv into SQLite
	$(PY) -m app.ingest --dataset data/dataset.csv

redis-up:         ## start the 3 Redis cache nodes (Docker containers on :6379-6381)
	docker compose up -d

redis-down:       ## stop + remove the Redis cache nodes
	docker compose down

redis-up-local:   ## no-Docker fallback: start 3 local redis-servers on :6379-6381
	@command -v redis-server >/dev/null || { echo "redis-server not found (brew install redis)"; exit 1; }
	@for p in 6379 6380 6381; do \
		redis-server --port $$p --daemonize yes --save "" \
			--maxmemory 256mb --maxmemory-policy allkeys-lru \
			--logfile /tmp/typeahead-redis-$$p.log && echo "  redis up on :$$p"; \
	done

redis-down-local: ## stop the local redis-servers started by redis-up-local
	@for p in 6379 6380 6381; do redis-cli -p $$p shutdown nosave 2>/dev/null && echo "  redis :$$p stopped" || true; done

run:              ## start the API + UI  (cache must be up: `make redis-up` OR `make redis-up-local`)
	./.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port $(PORT)

test:             ## run the test suite
	$(PY) -m pytest -q

bench:            ## benchmark latency + cache + batch against a running server
	$(PY) scripts/bench.py --base http://127.0.0.1:$(PORT)

demo-hash:        ## demonstrate consistent-hashing distribution + remap
	$(PY) scripts/consistent_hash_demo.py

demo-crash:       ## demonstrate batch-write durability (WAL off loses, WAL on recovers)
	$(PY) scripts/crash_demo.py

clean:
	rm -f data/typeahead.db data/typeahead.db-wal data/typeahead.db-shm data/search.wal
