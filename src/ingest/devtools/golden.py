"""`ingest golden`: write the expected parse output for recorded fixtures."""

import re
from datetime import date
from zoneinfo import ZoneInfo

from ingest.devtools.fixtures import (
    AuthoringError,
    check_name,
    fixture_names,
    golden_path,
    golden_rows,
    golden_text,
    off_day_message,
    read_fixture,
    recorded_date,
    unrecorded_message,
)
from ingest.manifest import DatasetSpec
from ingest.registry import LoadedSource
from ingest.sdk import Observation, periods_in_day
from ingest.validate import ValidationFailed, validate


def _parse(source: LoadedSource, dataset: str, name: str) -> list[Observation]:
    spec = source.manifest.datasets[dataset]
    try:
        payload = read_fixture(source.path, dataset, name)
        observations = list(source.datasets[dataset].parse(payload))
        validate(observations, spec, payload.fetched_at)
    except ValidationFailed as e:
        raise AuthoringError(
            f"fixture '{name}' fails validation, no golden written: "
            + "; ".join(e.reasons[:10])
        ) from e
    except FileNotFoundError as e:
        raise AuthoringError(f"fixture '{name}' not found: {e.filename}") from e
    except AuthoringError:
        raise
    except Exception as e:
        raise AuthoringError(
            f"parse failed on fixture '{name}': {type(e).__name__}: {e}"
        ) from e
    return observations


def _series_lines(
    spec: DatasetSpec, day: date, observations: list[Observation]
) -> list[str]:
    lines = []
    for s in sorted(spec.series, key=lambda s: (s.area, s.variable)):
        mine = [o for o in observations if (o.area, o.variable) == (s.area, s.variable)]
        expected = periods_in_day(day, spec.timezone, s.resolution)
        got = [o.value for o in mine if o.value is not None]
        nulls = len(mine) - len(got)
        twice = len(mine) - len({o.delivery_start for o in mine})
        notes = (f", {nulls} null" if nulls else "") + (
            f", {twice} periods twice" if twice else ""
        )
        stats = f", min {min(got)}, max {max(got)}" if got else ""
        lines.append(
            f"  {s.area}/{s.variable}: {len(mine)} of {expected} periods{notes}{stats}"
        )
    return lines


def _summary(
    source: LoadedSource, dataset: str, name: str, observations: list[Observation]
) -> list[str]:
    spec = source.manifest.datasets[dataset]
    zone = ZoneInfo(spec.timezone)
    day = recorded_date(source.path, dataset, name)
    assert day is not None
    ordered = sorted(o.delivery_start for o in observations)
    span = ""
    if ordered:
        ends = [
            f"{t:%Y-%m-%dT%H:%M:%SZ} ({t.astimezone(zone).isoformat()})"
            for t in (ordered[0], ordered[-1])
        ]
        span = f", first {ends[0]}, last {ends[1]}"
    lines = [f"{name}: {len(observations)} observations{span}, recorded for {day}"]
    return lines + _series_lines(spec, day, observations)


def golden(source: LoadedSource, dataset: str, name: str | None) -> str:
    """Write goldens for one fixture or all; return a summary to check by eye."""
    sid, spec = source.manifest.id, source.manifest.datasets[dataset]
    names = [check_name(name)] if name else fixture_names(source.path, dataset)
    if not names:
        raise AuthoringError(
            f"sources/{sid}: dataset '{dataset}' has no fixture. "
            f"Run: ingest record {sid} {dataset} --date YYYY-MM-DD --name normal"
        )
    out: list[tuple[str, str]] = []
    lines: list[str] = []
    # A day fetched in several requests (normal, normal-2, ...) also gets a total.
    days: dict[tuple[str, date], list[tuple[str, list[Observation]]]] = {}
    for n in names:
        observations = _parse(source, dataset, n)
        day = recorded_date(source.path, dataset, n)
        if day is None:
            raise AuthoringError(unrecorded_message(sid, dataset, n))
        problem = off_day_message(observations, day, spec.timezone, f"fixture '{n}'")
        if problem:
            raise AuthoringError(f"no golden written. {problem}")
        out.append((n, golden_text(golden_rows(observations))))
        lines += _summary(source, dataset, n, observations)
        days.setdefault((re.sub(r"-\d+$", "", n), day), []).append((n, observations))
    for (_, day), parts in days.items():
        if len(parts) > 1:
            every = [o for _, obs in parts for o in obs]
            joined = " + ".join(n for n, _ in parts)
            lines.append(f"{joined} ({day}), per day: {len(every)} observations")
            lines += _series_lines(spec, day, every)
    for n, text in out:
        path = golden_path(source.path, dataset, n)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return "\n".join(lines) + "\nCheck the numbers above by eye, then run: make check"
