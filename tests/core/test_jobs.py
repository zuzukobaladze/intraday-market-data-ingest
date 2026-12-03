"""`ingest render-jobs`: the scheduled jobs follow from the manifests alone."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from ingest.cli import main
from ingest.registry import DEFAULT_ROOT, load_source, source_ids

REPO = Path(__file__).parents[2]

MANIFEST = """\
id: {sid}
owner: me
description: Demo
enabled: {enabled}
terms: {{url: "https://x", licence: open, redistribution: true}}
http: {{base_url: "https://example.com", rate_limit_per_minute: 10{auth}}}
datasets:
{datasets}"""

DATASET = """\
  {name}:
    schedule: "{schedule}"
    timezone: Europe/Prague
    lookback: PT2H
    freshness: PT1H
    period_indexed: false
    series:
      - {{area: CZ, variable: price, unit: EUR, resolution: PT15M, min: 0, max: 10}}
"""


def add_source(
    root: Path,
    sid: str,
    datasets: dict[str, str],
    *,
    enabled: bool = True,
    secret_env: str | None = None,
) -> None:
    folder = root / sid
    folder.mkdir(parents=True)
    text = "".join(DATASET.format(name=n, schedule=s) for n, s in datasets.items())
    auth = (
        f", auth: {{kind: header, name: X-Key, secret_env: {secret_env}}}"
        if secret_env
        else ""
    )
    (folder / "source.yaml").write_text(
        MANIFEST.format(sid=sid, enabled=str(enabled).lower(), datasets=text, auth=auth)
    )
    keys = ", ".join(f"{n!r}: None" for n in datasets)
    (folder / "scraper.py").write_text(f"DATASETS = {{{keys}}}\n")


def render(
    root: Path, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, list[dict[str, object]], str]:
    code = main(["--sources", str(root), "render-jobs", *args])
    out, err = capsys.readouterr()
    jobs = yaml.safe_load(out)["jobs"] if code == 0 else []
    return code, jobs, err


def test_renders_enabled_sources_only_unless_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "live", {"prices": "*/10 * * * *"})
    add_source(tmp_path, "idle", {"prices": "0 * * * *"}, enabled=False)
    code, jobs, _ = render(tmp_path, capsys)
    assert code == 0
    assert jobs == [
        {
            "name": "live-prices",
            "source": "live",
            "dataset": "prices",
            "schedule": "*/10 * * * *",
            "timezone": "Europe/Prague",
            "intervalSeconds": 600,
            "secretEnv": None,
        }
    ]
    code, jobs, _ = render(tmp_path, capsys, "--all")
    assert [j["name"] for j in jobs] == ["idle-prices", "live-prices"]


def test_each_job_names_its_sources_secret_variable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The chart mounts that one key into the source's own CronJobs, nothing else."""
    add_source(
        tmp_path,
        "keyed",
        {"a": "0 * * * *", "b": "5 * * * *"},
        secret_env="INGEST_SECRET_KEYED_TOKEN",
    )
    add_source(tmp_path, "open", {"c": "0 * * * *"})
    _, jobs, _ = render(tmp_path, capsys)
    assert {j["name"]: j["secretEnv"] for j in jobs} == {
        "keyed-a": "INGEST_SECRET_KEYED_TOKEN",
        "keyed-b": "INGEST_SECRET_KEYED_TOKEN",
        "open-c": None,
    }


def test_name_replaces_underscores_with_hyphens(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "my_market", {"ida_prices": "0 * * * *"})
    _, jobs, _ = render(tmp_path, capsys)
    assert jobs[0]["name"] == "my-market-ida-prices"
    assert (jobs[0]["source"], jobs[0]["dataset"]) == ("my_market", "ida_prices")


def test_over_long_name_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "s" * 30, {"d" * 30: "0 * * * *"})
    code, _, err = render(tmp_path, capsys)
    assert code == 2
    assert len(err.strip().splitlines()) == 1
    assert "s" * 30 in err and "d" * 30 in err and "52" in err


def test_colliding_names_are_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "a_b", {"c": "0 * * * *"})
    add_source(tmp_path, "a", {"b_c": "0 * * * *"})
    code, _, err = render(tmp_path, capsys)
    assert code == 2
    assert len(err.strip().splitlines()) == 1
    assert "a-b-c" in err and "a_b c" in err and "a b_c" in err


def test_secret_variable_of_another_source_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """INGEST_SECRET_DEMO_X_KEY starts with demo's prefix too, but belongs to demo_x."""
    add_source(
        tmp_path, "demo", {"a": "0 * * * *"}, secret_env="INGEST_SECRET_DEMO_X_KEY"
    )
    add_source(tmp_path, "demo_x", {"b": "0 * * * *"})
    code, _, err = render(tmp_path, capsys)
    assert code == 2
    assert len(err.strip().splitlines()) == 1
    assert "demo" in err and "demo_x" in err and "INGEST_SECRET_DEMO_X_KEY" in err


def test_secret_variable_under_its_own_longer_prefix_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "demo", {"a": "0 * * * *"})
    add_source(
        tmp_path, "demo_x", {"b": "0 * * * *"}, secret_env="INGEST_SECRET_DEMO_X_KEY"
    )
    code, jobs, _ = render(tmp_path, capsys)
    assert code == 0
    assert {j["name"]: j["secretEnv"] for j in jobs}["demo-x-b"] == (
        "INGEST_SECRET_DEMO_X_KEY"
    )


@pytest.mark.parametrize(
    ("schedule", "seconds"),
    [("*/10 * * * *", 600), ("0 * * * *", 3600), ("0 13 * * *", None)],
)
def test_interval_seconds(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    schedule: str,
    seconds: int | None,
) -> None:
    add_source(tmp_path, "demo", {"prices": schedule})
    _, jobs, _ = render(tmp_path, capsys)
    assert jobs[0]["intervalSeconds"] == seconds


def test_adding_a_source_folder_only_adds_its_jobs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "first", {"prices": "*/5 * * * *"})
    _, before, _ = render(tmp_path, capsys)
    add_source(tmp_path, "second", {"volumes": "0 * * * *", "prices": "*/15 * * * *"})
    _, after, _ = render(tmp_path, capsys)
    assert [j for j in after if j["source"] != "second"] == before
    assert {j["name"] for j in after if j["source"] == "second"} == {
        "second-prices",
        "second-volumes",
    }


def test_probe_prefix_is_reserved(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "probe", {"example_prices": "0 * * * *"})
    code, _, err = render(tmp_path, capsys)
    assert code == 2
    assert len(err.strip().splitlines()) == 1
    assert "probe-example-prices" in err and "probe example_prices" in err


def test_name_must_be_a_dns_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_source(tmp_path, "a", {"b_": "0 * * * *"})
    code, _, err = render(tmp_path, capsys)
    assert code == 2
    assert len(err.strip().splitlines()) == 1
    assert "'a-b-'" in err and "a b_" in err


def test_example_source_has_the_probe_dataset() -> None:
    """The chart's probe-example-prices CronJob runs `ingest run example prices`."""
    assert "prices" in load_source(DEFAULT_ROOT, "example").manifest.datasets


def test_repository_sources_render(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["render-jobs", "--all"])
    err = capsys.readouterr().err.strip()
    assert code == 0, (
        f"{err}\nEvery dataset becomes a CronJob named <source>-<dataset> (underscores "
        "become hyphens); that name must be at most 52 characters, unique, and must "
        "not start with probe-. Shorten or rename the source or dataset id."
    )


# A source id hard-coded into deploy/: as a `run` argument, a label value, a `source`
# value, or a CronJob name. A plain word (a source called `kind`, `helm`, `image`)
# is not a reference.
def hardcoded(text: str, sid: str) -> bool:
    i = re.escape(sid)
    end = r"""(?![^"'\s,\])])"""  # then a quote, space, comma, bracket or the end
    return any(
        re.search(p, text)
        for p in (
            rf"\brun[\"']?\s*,?\s*[\"']?{i}{end}",
            rf"ingest/source[\"']?\s*[:=]\s*[\"']?{i}{end}",
            rf"\bsource[\"']?\s*(?:[:=]\s*[\"']?|\s+[\"']){i}{end}",
            rf"\bcronjob/{i}-",
        )
    )


def deploy_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "deploy"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out
    return [REPO / f for f in out]


def test_deploy_names_no_source() -> None:
    """Scheduling comes from render-jobs; no file under deploy/ hard-codes a source.
    `example`, the offline reference source, is the platform's own probe."""
    ids = [i for i in source_ids(DEFAULT_ROOT) if i != "example"]
    hits = [
        f"{f.relative_to(REPO)}: {sid}"
        for f in deploy_files()
        for sid in ids
        if hardcoded(f.read_text(errors="replace"), sid)
    ]
    assert not hits, f"deploy/ hard-codes a source: {hits}"


@pytest.mark.parametrize("sid", ["kind", "helm", "ingest", "image", "source"])
def test_a_source_named_like_a_tool_is_not_a_reference(sid: str) -> None:
    for f in deploy_files():
        assert not hardcoded(f.read_text(errors="replace"), sid), f


@pytest.mark.parametrize(
    "text",
    [
        'args: ["run", "kind", "prices"]',
        '(list "run" "kind" "prices")',
        "command: ingest run kind prices",
        "ingest/source: kind",
        '"source" "kind" "dataset" "prices"',
        'source = "kind"',
        "kubectl create job --from=cronjob/kind-prices x",
    ],
)
def test_a_hard_coded_source_is_found(text: str) -> None:
    assert hardcoded(text, "kind")
