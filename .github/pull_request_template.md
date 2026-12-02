## Source

Name:
Terms of use (link):

## Datasets

| Dataset | Schedule | Lookback | Lookahead | Freshness | Why these values |
|---|---|---|---|---|---|
| | | | | | |

## How the golden output was checked

Which day, which two or three values, compared with what page of the source:

## Checklist

- [ ] Only `sources/<id>/` changed, for one source (`ingest check-scope`)
- [ ] Terms or licence found and they do not forbid automated access (link above); `terms.redistribution` set from the licence
- [ ] `source.yaml` has no placeholders; unit and currency exactly as the source reports them (reviewer checks)
- [ ] `fetch` uses only the supplied client; no secrets in code, fixtures or logs
- [ ] A clock-change day is recorded if the dataset is period-indexed
- [ ] `parse` is pure and returns nothing for "not published yet" and raises `ParseError` on error documents
- [ ] Golden output checked by eye against the source (above)
- [ ] `make check` passes
- [ ] Ran `uv run ingest run <id> <dataset>` twice locally (needs `make db` and `uv run ingest migrate`); the second run inserted 0 rows (unless the provider published new values in between). Both log lines:

```
```

## Shared-code change? Why

No
