# 4. The split between `fetch` and `parse`, and SDK-only imports

## Context

A source is written by someone else, possibly a junior with an agent, and runs inside
the platform with its database and object-store credentials. Its tests must not depend
on the network, and a stored payload must stay parseable after a parser fix. Rules that
exist only as text do not hold (design, anti-goals); they need a check.

Alternatives:

- **One `scrape()` function per dataset** that fetches and returns observations.
  Rejected: the split is the main guardrail. A pure parser can be tested from fixtures
  with the network blocked, and any stored payload can be parsed again after a bug fix
  (design, 7.1).
- **A list of banned imports only** (ruff's banned-API rule). Kept, but not enough on
  its own: in part 1 the denylist still let `pytest`, `sys` and the test modules in. It
  was turned into an allowlist. (Recorded in the build notes, which are not in the
  repository.)
- **A sandbox for source code.** Not built. The static checks raise the bar; review and
  the scope check ([record 5](0005-scope-check-and-edit-hook.md)) remain the last line.

## Decision

Each dataset has two functions
([`src/ingest/sdk/source.py`](../../src/ingest/sdk/source.py)):

- `fetch(window, client)` returns raw payloads. It is the only place with network
  access, and only through the client the platform passes in
  ([`src/ingest/sdk/http.py`](../../src/ingest/sdk/http.py)): rate limit, retries on
  transport errors, 429 and 5xx, timeouts, a fixed User-Agent, the source's own key
  from the environment, and redaction of that key in stored URLs.
- `parse(raw)` returns observations. It is pure: the recorded payload (its content,
  status and `meta`) in, observations out. It raises `ParseError` on an error
  document, and returns nothing for "not published yet".

A source imports only `ingest.sdk` (the client, the models, `ParseError` and the
period helpers, [`src/ingest/sdk/__init__.py`](../../src/ingest/sdk/__init__.py)),
`defusedxml`, and a short standard-library allowlist. Four checks in `make check`
enforce it:

- `ingest lint-sources` ([`source_lint.py`](../../src/ingest/devtools/source_lint.py))
  parses source files without importing them: imports from the allowlist only; no
  `eval`, `exec`, `open`, `__import__`; no suppression comments (`noqa`,
  `type: ignore`); no symbolic links or stray files.
- import-linter (`[tool.importlinter]` in [`pyproject.toml`](../../pyproject.toml)):
  `sources` may not import any `ingest` module other than `ingest.sdk`.
- ruff banned-API: no `httpx`, `requests`, `urllib`, no clock calls.
- Contract tests ([`tests/contract/checks.py`](../../tests/contract/checks.py)) run with
  sockets disabled. They parse every fixture, compare with the expected output, and
  parse again in child processes under other hash seeds to catch order that depends on
  the process.

The SDK was written by agents under review, not by hand by the candidate as the design
planned (section 8).

## What it costs

- The lint is static. Deliberate effort gets past it: introspection, an allowed module
  that exposes `os`, patching SDK attributes at import. Review and `scope` remain.
- Source code runs with the database owner role and the object-store credentials in its
  environment. The lint and review are the only wall.
- Adding a standard-library module to the allowlist is a shared change.
- The contract cannot tell a parser that ignores its payload and hard-codes the recorded
  days. No check sees a response field that `parse` drops silently
  ([known limits](../known-limits.md), Harness).

## When to revisit

- Sources come from people outside the team: run each source in its own process with its
  own database role and no object-store credentials, so the lint is no longer the wall.
- A source needs a library outside the allowlist: a reviewed shared change.
