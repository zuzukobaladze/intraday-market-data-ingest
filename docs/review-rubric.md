# Review rubric for a source change

`make ai-review BASE=<ref> [HEAD=<ref>]` gives this file and the change to one headless
Claude session with no tools. The review is advisory, never a gate: it reads for what no
mechanical check can verify. `make check` and the contract tests cover the rest.

## How to answer (for the reviewing model)

You receive, after this rubric: the `git diff --stat`, every changed file at the head
with line numbers (fixtures cut to their first 4,000 characters; the golden files under
`expected/` left out), and the diff of files that already existed at the base. You
cannot open URLs or any other file.

For each question below, in order:

- Answer **Yes**, **No** or **Cannot tell**, then the evidence as `path:line` with the
  line's relevant words quoted, then one or two sentences of reasoning.
- A Yes needs evidence. When the evidence is missing, answer No or Cannot tell, never Yes.
- Judge the values against the rule in the question, not against the author's comments:
  a comment that says a value is a market limit is a claim to check, not proof.
- Answer for every dataset of the source; name the dataset and series when they differ.

End with a section **For the human reviewer to check by eye**: at most seven short
items, each naming what to open (a URL from the manifest, a provider page, the pull
request description) and what to compare.

Write plain Markdown. Do not repeat this rubric.

## Questions

1. **Terms.** Do the terms or licence the manifest names permit automated access, and
   does `terms.redistribution` match that licence (false unless it clearly allows
   redistribution)? Is an endpoint that the provider does not document named as
   undocumented (in a comment or the pull request), and do the terms not forbid reverse
   engineering? Look at `source.yaml` `terms` (url, licence, redistribution), `fetch`
   and any comment beside them. You cannot open the URL: say what the manifest claims,
   and put "open the terms URL" on the human list.

2. **Units.** Is every series' `unit` exactly the unit and currency the provider
   reports, and does `parse` pass values through without converting them (no scaling,
   no currency rate, no sign flip, no reported number replaced by null without the
   provider's definition or a market or physical limit it breaks (a value that cannot
   be a real reading))? Look at the `series` units in
   `source.yaml`, where `parse` builds each value in `scraper.py` (every `None` it
   emits for a reported number is listed under "Decisions for the reviewer"), and any
   unit or currency named in the fixtures (field names, headers, attributes).

3. **Bounds.** Is every `min`/`max` either a market or physical limit (a harmonised
   clearing price limit, a capacity, a peak load), or, for a quantity with no such
   limit, a loose sanity guard chosen from the quantity's definition, with a comment
   saying what the quantity is and why it has no limit? A bound is never derived from
   the values seen in the recorded days (their range, or a round number picked a little
   or a few orders above it): one value outside the bounds fails the whole run. A
   quantity with no market limit (imbalance and settlement prices, costs, spreads, any
   value that is a cost divided by a volume) can be many times its usual size in one
   period, so its guard sits far beyond anything its definition makes plausible; that
   is right, not a fault, however far it is from the fixtures. Answer No, naming the
   series, when a bound came from the fixtures, when a real value could reach it, or
   when a guard's comment does not say what the quantity is and why it has no limit.
   Look at every series' `min`/`max` and the comments beside them in `source.yaml`, and
   the values in the fixtures.

4. **Freshness.** Is each dataset's `freshness` at least the longest normal gap between
   new values of any one of its series, plus a margin, rather than the dataset's
   schedule or publication interval? A series filled once a day, after a settlement
   delay, or only on trading days sets the gap for the whole dataset. Look at
   `schedule` and `freshness` in `source.yaml`, how often each series gets a new period
   (fixtures, comments), and how `fetch` picks days.

5. **Lookback.** Does `lookback` cover how long the provider keeps revising a value
   (preliminary then final values, settlement corrections, a version or revision field
   in the response) and also one missed run? Look at `lookback` and `schedule` in
   `source.yaml`, fields such as version, revision, status or final in the fixtures,
   and whether `parse` uses or drops them.

6. **Lookahead.** Does `lookahead` match how far ahead the provider publishes: zero or
   absent for measurements and settlement, a day or two for auctions and forecasts?
   Look at `lookahead` in `source.yaml` and the delivery days in the fixtures relative
   to the day they were recorded (`*.meta.json`).

7. **Names.** Does every series follow the naming convention (`area` the bidding-zone
   code, not the provider's label, and `FROM>TO` such as `CZ>DE-LU` for a cross-border
   quantity; runs of a product that replace each other as separate series; `variable`
   snake_case, specific enough to stand alone, without area or unit),
   and can a reader who has never seen the provider tell what each variable measures
   from its name alone? Name every variable that is a copied provider field name or
   abbreviation, or that needs the provider's documentation to decode. Look at the
   `series` in `source.yaml` and how `parse` maps provider fields to variables.

8. **Not published vs error.** Does every dataset have a `not-published*` fixture, a
   real recorded answer for a day or period without data yet? Does `parse` tell "not
   published yet" from an error by the document's shape (a specific structure the
   provider uses for no data), and raise `ParseError` for anything else unexpected,
   instead of returning nothing for any empty, unknown or malformed document? If
   `http.not_published_status` is declared, is it justified by a `not-published*`
   fixture recorded with that status (`*.meta.json` `status`), and does `parse` return
   nothing only for that fixture's exact body? Look at the fixture names, the first
   checks in `parse`, the `not-published*` fixtures and `http` in `source.yaml`.

9. **Rate limit.** The client spaces the requests of one run at 60 /
   `rate_limit_per_minute` seconds, so a run never exceeds the limit by itself; each run
   paces only its own requests. Do a run's requests, at that pace, finish before the
   next run of the same dataset, and if several datasets of the source fire in the same
   minute, do their runs together stay within `rate_limit_per_minute`? Count requests per
   run for each dataset (local days in its window times requests per day, from `fetch`,
   `lookback` and `lookahead`), and add up the datasets whose schedules coincide. Look
   at `schedule`, `lookback`, `lookahead` and `http.rate_limit_per_minute` in
   `source.yaml`, and the loops in `fetch`. Show the sum and the time a run takes.

10. **Checked by eye.** Does the pull request description say which two or three values
    and period counts were compared with the provider's website, for which day and on
    which page? The description is not in this input: answer Cannot tell and put it on
    the human list, unless a file in the change records the comparison.

11. **Every field accounted for.** Is every field in the provider's response either
    declared as a series or deliberately dropped with a comment saying so (in `parse`
    or `source.yaml`)? List the fields of one record of each fixture and match them
    against the series and the code. Look at the `normal*` fixtures, `parse` and the
    `series` in `source.yaml`.
