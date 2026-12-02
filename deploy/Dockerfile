# The ingest application. Built by `make image` from the repository root:
#   docker build -f deploy/Dockerfile -t ingest:<tag> .
# .dockerignore lets in only the project metadata, src/ingest, sources (without
# fixtures/ and expected/) and db/migrations.
# Pinned by version and multi-architecture index digest.
ARG PYTHON_IMAGE=python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ghcr.io/astral-sh/uv:0.11.0@sha256:e49fde5daf002023f0a2e2643861ce9ca8a8da5b73d0e6db83ef82ff99969baf AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ingest src/ingest
COPY sources sources
COPY db/migrations db/migrations
# Not editable: the project is installed into the virtual environment as a wheel
# (ingest, sources and ingest/migrations), so the final image needs nothing else.
RUN uv sync --locked --no-dev --no-editable

FROM ${PYTHON_IMAGE}
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Numeric, so Kubernetes can verify runAsNonRoot.
USER 10001:10001
ENTRYPOINT ["ingest"]
