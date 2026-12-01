.PHONY: check fmt test-integration db

check:
	uv run ruff format --check
	uv run ruff check
	uv run mypy
	uv run lint-imports
	uv run ingest lint-sources
	uv run pytest -m "not integration"

fmt:
	uv run ruff format
	uv run ruff check --fix

export DATABASE_URL ?= postgresql://ingest:ingest@localhost:54329/ingest

# Exit code 5 means "no tests collected", which is fine while none exist.
test-integration:
	uv run pytest -m integration; code=$$?; [ $$code -eq 5 ] || exit $$code

db:
	@if docker inspect ingest-dev-db >/dev/null 2>&1; then \
		port=$$(docker inspect -f '{{(index .HostConfig.PortBindings "5432/tcp" 0).HostPort}}' ingest-dev-db 2>/dev/null); \
		if [ "$$port" != 54329 ]; then \
			echo "Container ingest-dev-db maps host port $$port, not 54329." >&2; \
			echo "Removing it destroys its data, so make db will not do it. To recreate it, run:" >&2; \
			echo "  docker container rm --force ingest-dev-db && make db" >&2; \
			exit 1; \
		fi; \
	fi
	@if docker inspect ingest-dev-db >/dev/null 2>&1; then docker start ingest-dev-db >/dev/null || exit 1; \
	else docker run -d --name ingest-dev-db -p 54329:5432 \
		-e POSTGRES_USER=ingest -e POSTGRES_PASSWORD=ingest -e POSTGRES_DB=ingest \
		timescale/timescaledb:2.31.2-pg18-oss >/dev/null || exit 1; fi
	@for i in $$(seq 1 60); do \
		docker exec ingest-dev-db pg_isready -h 127.0.0.1 -U ingest -d ingest -q && exit 0; sleep 1; \
	done; echo "ingest-dev-db did not accept connections within 60s" >&2; exit 1
