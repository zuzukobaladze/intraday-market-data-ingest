# 8. Terraform in two stages, and a job list rendered at deploy

## Context

One command must build the whole system on a laptop from infrastructure as code
(design, goal 5). Adding a source must not touch `deploy/` (goal 1), yet every dataset
needs its own CronJob and its own alert rules.

Alternatives:

- **One Terraform stage** for the cluster and everything in it. Rejected: the design
  held that the Kubernetes and Helm providers should not be configured from a cluster
  created in the same apply (7.4).
- **CronJobs written by hand** in the chart. Rejected: every new source would change
  `deploy/`.
- **The chart reads the manifests from `sources/`.** Rejected: Helm reads only files
  inside the chart, and copying the manifests into it would be a second place to keep
  in step (part 2 plan, deviations).
- **The database `Cluster` as a `kubernetes_manifest` resource.** Rejected: that
  resource needs the custom resource definition at plan time, which fails on a first
  apply that installs the operator in the same run (comment in `database.tf`).

## Decision

`make up` ([`Makefile`](../../Makefile)) runs, in order: a preflight check; `ingest
render-jobs` into a git-ignored file; the image build; stage 1; loading the image into
`kind`; stage 2; a smoke test.

- **Stage 1** ([`deploy/terraform/cluster/`](../../deploy/terraform/cluster/main.tf)):
  a `kind` cluster with one control plane and three workers. Its kubeconfig goes to a
  git-ignored file, never to `~/.kube/config`.
- **Stage 2** ([`deploy/terraform/platform/`](../../deploy/terraform/platform/main.tf)):
  reads only that kubeconfig path. Helm releases for the operator, the database (a
  local `manifests` chart), SeaweedFS, kube-prometheus-stack, the SQL exporter, and the
  application chart. Three namespaces: `cnpg-system`, `ingest`, `monitoring`.
- **The job list** ([`src/ingest/devtools/jobs.py`](../../src/ingest/devtools/jobs.py)):
  one entry per dataset of every enabled source, with name, schedule, time zone, the
  schedule's interval and the source's secret variable. It fails with a one-line message
  on a name over 52 characters, a name that is not a DNS label, a name starting with
  `probe-`, two datasets mapping to one name, or a secret variable that belongs to
  another source.
- **The chart** ([`deploy/chart/ingest/`](../../deploy/chart/ingest/)) renders the
  CronJobs and the alert rules from that same list
  ([record 10](0010-staleness-alerts-and-freshness.md)). The migrate Job is a
  pre-install and pre-upgrade hook. A hash of the chart files and the image ID are
  passed as values, so any template or image change is an upgrade and runs the
  migrations again ([`ingest.tf`](../../deploy/terraform/platform/ingest.tf)).

Evidence: `make up` took 612 s from nothing; no source pull request changed `deploy/`
or `.github/` ([deployment record](../evidence/sources-2026-12-04.txt), sections 2
and 4).

## What it costs

- `render-jobs` fails on any invalid manifest, so one bad source stops `make up` for
  every source. CI catches it before the merge.
- A merged source is scheduled at the next `make up`, not when it is merged. `e2e` does
  not run on a source pull request, so a source is first deployed after its merge.
- `make up` does not revert a hand edit to a live object; the Helm provider sees no
  drift. An interrupted `make up` is recovered with `make down && make up`.
- Terraform state is local, holds cluster-admin credentials, and is readable by other
  local users.
- `make up TF=tofu` is untested. On `make down` the `kind` provider also removes a
  `kind-ingest` context from `~/.kube/config` if one is there.

See [known limits](../known-limits.md) (Platform, CI).

## When to revisit

- A shared or real cluster: remote state with locking, and stage 1 replaced by the
  cluster that exists (the OpenShift path is not built).
- Sources should go live on merge: run the render and the chart upgrade from CI, or a
  deployment tool that follows `main`.
