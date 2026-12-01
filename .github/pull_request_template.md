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

- [ ] Only `sources/<id>/` changed, for one source (CI `scope` job)
- [ ] Terms of use read; automated access is allowed (link above)
- [ ] `source.yaml` has no placeholders; units and currency are as the source reports them
- [ ] `fetch` uses only the supplied client; no secrets in code, fixtures or logs
- [ ] A clock-change day is recorded if the dataset is period-indexed
- [ ] `parse` is pure and raises `ParseError` on error documents
- [ ] Golden output checked by eye against the source (above)
- [ ] `make check` passes

## Shared-code change? Why

No
