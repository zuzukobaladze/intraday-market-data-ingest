.PHONY: check fmt test-integration db

check:
	uv run ruff format --check
	uv run ruff check
	uv run mypy
	uv run lint-imports
	uv run pytest -m "not integration"

fmt:
	uv run ruff format
	uv run ruff check --fix

test-integration:
	uv run pytest -m integration

db:
	@docker start ingest-dev-db 2>/dev/null || docker run -d --name ingest-dev-db -p 5432:5432 \
		-e POSTGRES_USER=ingest -e POSTGRES_PASSWORD=ingest -e POSTGRES_DB=ingest \
		timescale/timescaledb:2.31.2-pg18-oss
