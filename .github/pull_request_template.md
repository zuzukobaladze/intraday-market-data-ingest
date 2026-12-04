## Source

Name:
Terms of use (link):

## Datasets

| Dataset | Schedule | Lookback | Lookahead | Freshness | Why these values |
|---|---|---|---|---|---|
| | | | | | |

## How the golden output was checked

Which day, which two or three values, compared with what page of the source:

## Decisions for the reviewer

Choices made with a conservative default instead of stopping, for the owner to confirm or overrule: series or areas left out and why (for example a licence that covers only some areas), names chosen, an undocumented endpoint used (which provider page calls it), and anything else the owner may decide otherwise. None: say so.

Every reported value that `parse` turns into `None`, with the provider's definition, or with the words "not defined by the provider" and why it cannot be a real reading (for example -999, outside the physical limits):

-

## Checklist

- [ ] Only `sources/<id>/` changed, for one source (`ingest check-scope`)
- [ ] Terms or licence found and they do not forbid automated access (link above); `terms.redistribution` set from the licence
- [ ] `source.yaml` has no placeholders; unit and currency exactly as the source reports them (reviewer checks)
- [ ] `fetch` uses only the supplied client; no secrets in code, fixtures or logs
- [ ] A clock-change day is recorded if the dataset is period-indexed or `fetch` makes several requests per day
- [ ] `parse` is pure and returns nothing for "not published yet" and raises `ParseError` on error documents (with `http.not_published_status`: nothing only for the exact recorded body)
- [ ] Golden output checked by eye against the source (above)
- [ ] `make check` passes
- [ ] Ran `make run-dev SOURCE=<id> DATASET=<dataset>` twice locally (needs `make db s3`); the second run inserted 0 rows (unless the provider published new values in between). Both log lines:

```
```

## Shared-code change? Why

No
