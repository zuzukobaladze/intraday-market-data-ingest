# 7. SeaweedFS behind the plain S3 API, with write-once keys

## Context

Every raw response is kept before it is parsed. The raw store is the replay log: it is
what `ingest reparse` reads after a parser fix
([record 3](0003-insert-if-changed-and-reparse.md)). A stored payload must never change,
and losing one node must not lose a payload or stop runs from storing new ones. Any S3
endpoint should replace the demo store by configuration only (design, 7.4).

Alternatives:

- **MinIO.** The design (7.4) says its free edition was archived upstream in April 2026.
  No other file backs this.
- **One SeaweedFS instance with a volume.** The plan's fallback, with the limit written
  out: losing its node loses the raw log until the node returns. Not needed; the
  replicated layout was stable.
- **Raw payloads on a local disk.** Kept for development only (`FsRawStore`, the
  default without `INGEST_RAW_S3_BUCKET`), so a source can be run without a cluster.

## Decision

**The store** ([`deploy/terraform/platform/objectstore.tf`](../../deploy/terraform/platform/objectstore.tf)):
SeaweedFS with three masters, three volume servers with replication `001` (every object
on two nodes), and two filers that each run the S3 gateway, one of each per worker.
One S3 endpoint inside the cluster. The bucket has versioning on, set by a Job that is
safe to run again. The only identity is a generated key pair; unsigned requests are
refused. A NetworkPolicy lets other pods reach only the S3 port, because the filer,
volume and master ports take unsigned requests.

**The client** (`S3RawStore` in [`src/ingest/rawstore.py`](../../src/ingest/rawstore.py)):
plain boto3 with path-style addressing. Endpoint, region and credentials come from the
standard AWS variables, so another S3 endpoint is a change of configuration.

**Write-once keys:** `{source}/{dataset}/{YYYY/MM/DD of fetched_at}/{run_id}-{seq}.raw`,
and a `.meta.json` beside it with the URL, status, media type, fetch time, run kind
and the SHA-256 of the content. Keys are unique per run. Each object is written with
`IfNoneMatch="*"`, so a second write to a key fails and the first bytes stay. The
sidecar is written first; a `.raw` therefore always has its metadata. Reading checks the
hash. An endpoint that does not support the conditional write gets a check-then-write,
marked as a `shortcut:` in the code.

## What it costs

- Eight small pods on a laptop, where one instance would hold the data.
- Write-once across two filers that sync asynchronously is not linearizable. Keys are
  unique per run and versioning keeps every version, so no bytes are lost.
- An endpoint that ignores the conditional write overwrites silently; versioning keeps
  the old bytes.
- The S3 identity has global admin rights. The NetworkPolicy covers ingress only, and
  the S3 port is open to every namespace (authentication guards it).
- After a node loss, new S3 connections can reach a dead gateway for a short time.
- Keys contain the database's run id. If the database is rebuilt and the bucket kept
  (reparse supports that), run ids start again, and a key already used on the same day
  makes the write fail. Nothing is overwritten; the run fails.
- The raw store is not backed up (README, Production gap).

See [known limits](../known-limits.md) (Platform).

## When to revisit

- Production: point the variables at a managed or existing S3 endpoint with backups,
  and an identity limited to this bucket.
- A bucket holds much more data: a lifecycle rule for old versions and old payloads.
- An endpoint without conditional writes must be used: the shortcut's race then needs a
  real fix, not only versioning.
