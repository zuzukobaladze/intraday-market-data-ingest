"""`ingest render-jobs`: one scheduled job per dataset, rendered from the manifests.

The deploy step feeds this list to the Helm chart (value `jobs`), so a new source
folder gets its CronJobs without any change under deploy/.
"""

import re
from collections.abc import Iterable
from pathlib import Path

import yaml

from ingest.manifest import ManifestError, cron_interval
from ingest.registry import discover

# Kubernetes' CronJob name limit: Job names add an 11-character suffix to it.
MAX_NAME = 52
_DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def _prefix(sid: str) -> str:
    return f"INGEST_SECRET_{sid.upper().replace('-', '_')}_"


def _check_secret_owner(sid: str, name: str, sources: Iterable[str]) -> None:
    """The manifest checks the source's own prefix; only here are all sources known."""
    for other in sources:
        if other != sid and name.startswith(_prefix(other)) and len(other) > len(sid):
            raise ManifestError(
                f"{sid} names secret variable {name!r}, which belongs to source "
                f"{other} (prefix {_prefix(other)}); use a name that does not "
                f"start with another source's prefix, e.g. {_prefix(sid)}TOKEN"
            )


def render_jobs(root: Path, include_disabled: bool = False) -> str:
    jobs: list[dict[str, object]] = []
    owner: dict[str, str] = {}
    sources = discover(root)
    for src in sources.values():
        if not (src.manifest.enabled or include_disabled):
            continue
        sid = src.manifest.id
        auth = src.manifest.http.auth
        if auth:
            _check_secret_owner(sid, auth.secret_env, sources)
        for dataset, spec in src.manifest.datasets.items():
            name = f"{sid}-{dataset}".replace("_", "-")
            where = f"{sid} {dataset}"
            if len(name) > MAX_NAME:
                raise ManifestError(
                    f"job name {name!r} ({where}) has {len(name)} characters, over "
                    f"Kubernetes' {MAX_NAME}; shorten the source or dataset id"
                )
            if not _DNS_LABEL.match(name):
                raise ManifestError(
                    f"job name {name!r} ({where}) must start and end with a letter "
                    "or digit; remove the leading or trailing underscore"
                )
            if name.startswith("probe-"):
                raise ManifestError(
                    f"job name {name!r} ({where}) starts with probe-, which is kept "
                    "for the platform's probe CronJobs; rename the source"
                )
            if name in owner:
                raise ManifestError(
                    f"{owner[name]} and {where} both map to job name {name!r}; "
                    "rename one of the datasets"
                )
            owner[name] = where
            interval = cron_interval(spec.schedule)
            jobs.append(
                {
                    "name": name,
                    "source": sid,
                    "dataset": dataset,
                    "schedule": spec.schedule,
                    "timezone": spec.timezone,
                    "intervalSeconds": int(interval.total_seconds())
                    if interval
                    else None,
                    # The one key of the shared Secret the chart mounts into this job.
                    "secretEnv": auth.secret_env if auth else None,
                }
            )
    return yaml.safe_dump({"jobs": jobs}, sort_keys=False)
