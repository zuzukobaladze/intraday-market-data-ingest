"""`ingest golden`: write the expected parse output for recorded fixtures."""

from collections import defaultdict
from zoneinfo import ZoneInfo

from ingest.devtools.fixtures import (
    AuthoringError,
    check_name,
    fixture_names,
    golden_path,
    golden_rows,
    golden_text,
    read_fixture,
)
from ingest.registry import LoadedSource
from ingest.validate import ValidationFailed, validate


def golden(source: LoadedSource, dataset: str, name: str | None) -> str:
    """Write goldens for one fixture or all; return a summary to check by eye."""
    sid, spec = source.manifest.id, source.manifest.datasets[dataset]
    names = [check_name(name)] if name else fixture_names(source.path, dataset)
    if not names:
        raise AuthoringError(
            f"sources/{sid}: dataset '{dataset}' has no fixture. "
            f"Run: ingest record {sid} {dataset} --date YYYY-MM-DD --name normal"
        )
    zone = ZoneInfo(spec.timezone)
    out: list[tuple[str, str]] = []
    lines: list[str] = []
    for n in names:
        try:
            observations = list(
                source.datasets[dataset].parse(read_fixture(source.path, dataset, n))
            )
            validate(observations, spec)
        except ValidationFailed as e:
            raise AuthoringError(
                f"fixture '{n}' fails validation, no golden written: "
                + "; ".join(e.reasons[:10])
            ) from e
        except FileNotFoundError as e:
            raise AuthoringError(f"fixture '{n}' not found: {e.filename}") from e
        except Exception as e:
            raise AuthoringError(
                f"parse failed on fixture '{n}': {type(e).__name__}: {e}"
            ) from e
        rows = golden_rows(observations)
        out.append((n, golden_text(rows)))
        days = {o.delivery_start.astimezone(zone).date() for o in observations}
        first = rows[0]["delivery_start"] if rows else "-"
        last = rows[-1]["delivery_start"] if rows else "-"
        lines.append(
            f"{n}: {len(rows)} observations, {first} to {last}, "
            f"{len(days)} local day(s) in {spec.timezone}"
        )
        values: dict[str, list[float]] = defaultdict(list)
        for o in observations:
            if o.value is not None:
                values[f"{o.area}/{o.variable}"].append(o.value)
        lines += [
            f"  {k}: min {min(v)}, max {max(v)}" for k, v in sorted(values.items())
        ]
    for n, text in out:
        path = golden_path(source.path, dataset, n)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return "\n".join(lines) + "\nCheck the numbers above by eye, then run: make check"
