"""The application chart, rendered by `helm template` (run by `make check-deploy`)."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.contract.checks import JOB_DEADLINE_SECONDS

pytestmark = pytest.mark.deploy

CHART = Path(__file__).parents[2] / "deploy" / "chart" / "ingest"
JOBS = [
    {
        "name": "alpha-prices",
        "source": "alpha",
        "dataset": "prices",
        "schedule": "*/10 * * * *",
        "timezone": "Europe/Prague",
        "intervalSeconds": 600,
        "secretEnv": "INGEST_SECRET_ALPHA_TOKEN",
    },
    {
        "name": "beta-imbalance-volumes",
        "source": "beta",
        "dataset": "imbalance_volumes",
        "schedule": "5 * * * *",
        "timezone": "America/New_York",
        "intervalSeconds": 3600,
        "secretEnv": None,
    },
]


IMAGE_ID = "sha256:c9906d4cc176d52c912d55828198aa8bc7978c47124997e4cdeca1d37e2511bb"


def render(tmp_path: Path, **values: Any) -> list[dict[str, Any]]:
    base: dict[str, Any] = {
        "image": {"repository": "ingest", "tag": "abc1234", "id": IMAGE_ID},
        "jobs": JOBS,
        "database": {"secretName": "db-app"},
        "s3": {"bucket": "raw", "endpoint": "http://s3:8333", "secretName": "s3"},
        "probe": {"enabled": True},
    }
    base.update(values)
    path = tmp_path / "values.yaml"
    path.write_text(json.dumps(base))
    out = subprocess.run(
        ["helm", "template", "ingest", str(CHART), "-n", "ingest", "-f", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def cronjobs(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "CronJob"}


def pod_templates(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    templates = []
    for d in docs:
        if d["kind"] == "CronJob":
            templates.append(d["spec"]["jobTemplate"]["spec"]["template"])
        elif d["kind"] == "Job":
            templates.append(d["spec"]["template"])
    return templates


def pod_specs(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t["spec"] for t in pod_templates(docs)]


def test_one_cronjob_per_job_and_the_probe(tmp_path: Path) -> None:
    docs = render(tmp_path)
    assert set(cronjobs(docs)) == {
        "alpha-prices",
        "beta-imbalance-volumes",
        "probe-example-prices",
    }
    assert sorted(d["kind"] for d in docs) == (
        ["ConfigMap"] + ["CronJob"] * 3 + ["Job", "PrometheusRule"]
    )
    probe = cronjobs(docs)["probe-example-prices"]
    assert probe["spec"]["suspend"] is True
    container = probe["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    assert container[0]["args"] == ["run", "example", "prices"]


def test_probe_is_optional(tmp_path: Path) -> None:
    docs = render(tmp_path, probe={"enabled": False})
    assert set(cronjobs(docs)) == {"alpha-prices", "beta-imbalance-volumes"}


def test_every_cronjob_is_bounded(tmp_path: Path) -> None:
    for name, cj in cronjobs(render(tmp_path)).items():
        spec = cj["spec"]
        job = spec["jobTemplate"]["spec"]
        assert spec["concurrencyPolicy"] == "Forbid", name
        assert spec["startingDeadlineSeconds"] == 300, name
        assert (spec["successfulJobsHistoryLimit"], spec["failedJobsHistoryLimit"]) == (
            3,
            3,
        )
        assert job["backoffLimit"] == 2, name
        assert job["activeDeadlineSeconds"] == 600, name
        # The contract's request-time limit must equal the deadline it stands for.
        assert job["activeDeadlineSeconds"] == JOB_DEADLINE_SECONDS, name
        assert job["ttlSecondsAfterFinished"] == 3600, name
        assert job["template"]["spec"]["restartPolicy"] == "Never", name
        # Exit 3 is a deterministic failure (validation, parse): no retry.
        assert job["podFailurePolicy"] == {
            "rules": [
                {
                    "action": "FailJob",
                    "onExitCodes": {
                        "containerName": "ingest",
                        "operator": "In",
                        "values": [3],
                    },
                }
            ]
        }, name


def test_cronjob_runs_its_dataset(tmp_path: Path) -> None:
    cj = cronjobs(render(tmp_path))["beta-imbalance-volumes"]
    assert cj["spec"]["schedule"] == "5 * * * *"
    assert cj["metadata"]["labels"]["ingest/source"] == "beta"
    assert cj["metadata"]["labels"]["ingest/dataset"] == "imbalance_volumes"
    pod = cj["spec"]["jobTemplate"]["spec"]["template"]
    assert pod["metadata"]["labels"]["ingest/dataset"] == "imbalance_volumes"
    container = pod["spec"]["containers"][0]
    assert container["image"] == "ingest:abc1234"
    assert container["args"] == ["run", "beta", "imbalance_volumes"]
    assert container["resources"]["requests"] and container["resources"]["limits"]


def test_cronjob_carries_manifest_timezone(tmp_path: Path) -> None:
    jobs = cronjobs(render(tmp_path))
    assert jobs["alpha-prices"]["spec"]["timeZone"] == "Europe/Prague"
    assert jobs["beta-imbalance-volumes"]["spec"]["timeZone"] == "America/New_York"


def test_no_container_runs_as_root(tmp_path: Path) -> None:
    specs = pod_specs(render(tmp_path))
    assert len(specs) == 4
    for spec in specs:
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert spec["securityContext"]["runAsUser"] != 0
        for c in spec["containers"]:
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False
            assert sc["readOnlyRootFilesystem"] is True
            assert sc["capabilities"]["drop"] == ["ALL"]


def test_secrets_are_referenced_never_literal(tmp_path: Path) -> None:
    docs = render(tmp_path, sourceSecretsName="ingest-source-secrets")
    assert all(d["kind"] != "Secret" for d in docs)
    for spec in pod_specs(docs):
        c = spec["containers"][0]
        assert "envFrom" not in c
        env = {e["name"]: e for e in c["env"]}
        assert env["DATABASE_URL"] == {
            "name": "DATABASE_URL",
            "valueFrom": {"secretKeyRef": {"name": "db-app", "key": "uri"}},
        }
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            assert env[key] == {
                "name": key,
                "valueFrom": {"secretKeyRef": {"name": "s3", "key": key}},
            }
        assert env["INGEST_RAW_S3_BUCKET"]["value"] == "raw"
        assert env["AWS_ENDPOINT_URL_S3"]["value"] == "http://s3:8333"
        assert env["AWS_DEFAULT_REGION"]["value"] == "us-east-1"


def source_secret_env(template: dict[str, Any]) -> list[dict[str, Any]]:
    env = template["spec"]["containers"][0]["env"]
    return [e for e in env if e["name"].startswith("INGEST_SECRET_")]


def test_a_source_gets_only_its_own_secret_key(tmp_path: Path) -> None:
    """Exactly the key its manifest names, from the shared Secret, into its own
    CronJobs; an unkeyed source, the probe and the migrate Job get none."""
    docs = render(tmp_path, sourceSecretsName="ingest-source-secrets")
    keyed = cronjobs(docs)["alpha-prices"]["spec"]["jobTemplate"]["spec"]["template"]
    assert source_secret_env(keyed) == [
        {
            "name": "INGEST_SECRET_ALPHA_TOKEN",
            "valueFrom": {
                "secretKeyRef": {
                    "name": "ingest-source-secrets",
                    "key": "INGEST_SECRET_ALPHA_TOKEN",
                    "optional": True,
                }
            },
        }
    ]
    others = [t for t in pod_templates(docs) if t is not keyed]
    assert len(others) == 3
    for t in others:
        assert source_secret_env(t) == [], t["metadata"]["labels"]


def test_migrate_job_is_a_pre_install_and_pre_upgrade_hook(tmp_path: Path) -> None:
    (job,) = [d for d in render(tmp_path) if d["kind"] == "Job"]
    hooks = job["metadata"]["annotations"]["helm.sh/hook"].split(",")
    assert sorted(hooks) == ["pre-install", "pre-upgrade"]
    assert (
        "before-hook-creation"
        in job["metadata"]["annotations"]["helm.sh/hook-delete-policy"]
    )
    assert job["spec"]["template"]["spec"]["containers"][0]["args"] == ["migrate"]


def test_image_tag_is_required(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError) as e:
        render(tmp_path, image={"repository": "ingest", "tag": "", "id": IMAGE_ID})
    assert "image.tag" in e.value.stderr


def test_every_pod_carries_the_image_id(tmp_path: Path) -> None:
    """A rebuilt image under the same tag still changes the release, so the
    pre-upgrade migrate hook runs."""
    templates = pod_templates(render(tmp_path))
    assert len(templates) == 4
    for t in templates:
        assert t["metadata"]["annotations"]["ingest/image-id"] == IMAGE_ID


def test_image_id_is_required(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError) as e:
        render(tmp_path, image={"repository": "ingest", "tag": "abc1234", "id": ""})
    assert "image.id" in e.value.stderr


def alert_rules(docs: list[dict[str, Any]], alert: str) -> list[dict[str, Any]]:
    (rule,) = [d for d in docs if d["kind"] == "PrometheusRule"]
    return [
        r for g in rule["spec"]["groups"] for r in g["rules"] if r["alert"] == alert
    ]


def test_one_cronjob_alert_per_job_with_its_threshold(tmp_path: Path) -> None:
    jobs = [
        *JOBS,
        {**JOBS[0], "name": "gamma-fast", "intervalSeconds": 60},
        {**JOBS[0], "name": "delta-irregular", "intervalSeconds": None},
    ]
    rules = alert_rules(render(tmp_path, jobs=jobs), "IngestCronJobNotSucceeding")
    thresholds = {}
    for r in rules:
        expr = " ".join(r["expr"].split())
        (name,) = set(re.findall(r'cronjob="([^"]+)"', expr))
        assert 'namespace="ingest"' in expr, expr
        sel = f'{{namespace="ingest", cronjob="{name}"}}'
        # A CronJob that never succeeded has no last-success sample: the creation
        # time stands in, or the rule could never fire for it.
        assert f"(kube_cronjob_status_last_successful_time{sel} " in expr, expr
        assert f"or kube_cronjob_created{sel})" in expr, expr
        thresholds[name] = int(expr.rsplit(">", 1)[1])
    # 3 x the interval, at least 15 minutes; 26 hours without an interval. The
    # suspended probe gets no rule.
    assert thresholds == {
        "alpha-prices": 1800,
        "beta-imbalance-volumes": 10800,
        "gamma-fast": 900,
        "delta-irregular": 93600,
    }


def test_one_series_stale_rule_per_job_and_one_absent_rule(tmp_path: Path) -> None:
    rules = alert_rules(render(tmp_path), "IngestSeriesStale")
    assert all(r["for"] == "10m" for r in rules), rules
    # When the target metric is gone altogether (exporter or its database down) the
    # same alert fires instead of going silent.
    (absent,) = [r for r in rules if "absent(" in r["expr"]]
    assert absent["expr"].strip() == "absent(ingest_series_freshness_target_seconds)"
    assert "exporter" in absent["annotations"]["summary"]
    # One rule per job, matched per series whatever other labels the scrape adds. The
    # suspended probe (example/prices) is not a job, so a series it wrote never alerts;
    # neither does a dataset removed from the manifests.
    selected = set()
    for r in rules:
        if r is absent:
            continue
        expr = " ".join(r["expr"].split())
        (source,) = set(re.findall(r'source="([^"]+)"', expr))
        (dataset,) = set(re.findall(r'dataset="([^"]+)"', expr))
        sel = f'{{source="{source}", dataset="{dataset}"}}'
        assert expr == (
            f"ingest_series_age_seconds{sel} > on (source, dataset, area, variable) "
            f"ingest_series_freshness_target_seconds{sel}"
        ), expr
        selected.add((source, dataset))
    assert len(rules) == len(JOBS) + 1
    assert selected == {("alpha", "prices"), ("beta", "imbalance_volumes")}


def test_dashboard_is_a_grafana_sidecar_configmap(tmp_path: Path) -> None:
    (cm,) = [d for d in render(tmp_path) if d["kind"] == "ConfigMap"]
    assert cm["metadata"]["labels"]["grafana_dashboard"] == "1"
    dashboard = json.loads(cm["data"]["ingest.json"])
    exprs = " ".join(
        t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])
    )
    for metric in (
        "ingest_runs_total",
        "ingest_rows_inserted_total",
        "ingest_series_age_seconds",
        "ingest_series_freshness_target_seconds",
        "cnpg_pg_replication_lag",
    ):
        assert metric in exprs, metric


def test_monitoring_is_optional(tmp_path: Path) -> None:
    """Renders where the PrometheusRule CRD is absent."""
    docs = render(tmp_path, monitoring={"enabled": False})
    assert sorted(d["kind"] for d in docs) == ["CronJob"] * 3 + ["Job"]
