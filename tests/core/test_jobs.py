"""`ingest render-jobs`: the scheduled jobs follow from the manifests alone."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from ingest.cli import main
from ingest.registry import DEFAULT_ROOT, source_ids

REPO = Path(__file__).parents[2]

MANIFEST = """\
id: {sid}
owner: me
description: Demo
enabled: {enabled}
terms: {{url: "https://x", licence: open, redistribution: true}}
http: {{base_url: "https://example.com", rate_limit_per_minute: 10}}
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
) -> None:
    folder = root / sid
    folder.mkdir(parents=True)
    text = "".join(DATASET.format(name=n, schedule=s) for n, s in datasets.items())
    (folder / "source.yaml").write_text(
        MANIFEST.format(sid=sid, enabled=str(enabled).lower(), datasets=text)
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
        }
    ]
    code, jobs, _ = render(tmp_path, capsys, "--all")
    assert [j["name"] for j in jobs] == ["idle-prices", "live-prices"]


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


def test_repository_sources_render() -> None:
    assert main(["render-jobs", "--all"]) == 0


def test_deploy_names_no_source() -> None:
    """Scheduling comes from render-jobs; no tracked file under deploy/ names a source.
    `example`, the offline reference source, is the platform's own probe."""
    files = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "deploy"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert files
    ids = [i for i in source_ids(DEFAULT_ROOT) if i != "example"]
    pattern = re.compile(rf"(?<![a-z0-9])({'|'.join(ids)})(?![a-z0-9])", re.I)
    hits = [
        f"{f}: {m.group(0)}"
        for f in files
        for m in [pattern.search((REPO / f).read_text(errors="replace"))]
        if m
    ]
    assert not hits, f"deploy/ names a source: {hits}"
