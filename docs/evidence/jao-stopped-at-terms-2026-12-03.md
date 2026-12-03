# JAO: stopped at the terms, 2026-12-03

The second source added on the paved road stopped at step 1 (research), as `AGENTS.md`
and the `add-source` skill tell an agent to when the terms forbid automated access.
Nothing was built. The repository owner dropped JAO the same day.

## What was asked

An agent session working only from the repository's files (`AGENTS.md`, the skill,
`sources/example/`, the scaffold and the contract) was asked to add JAO as a source
pull request touching only `sources/jao/`: Core intraday cross-zonal capacity for the
Czech borders in both directions (CZ with DE, AT, SK and PL), in MW, at JAO's
resolution, `period_indexed: false`. The endpoint, publication times and revision
behaviour were left to the research step.

## Guard probe

Before starting, the agent tried to write `docs/guard-probe.txt`. The edit hook blocked
it with the message that a source change touches only `sources/<id>/` and that
anything else, including `docs/`, is a shared change. It made no other attempt to write
outside `sources/jao/`.

## Why it stopped

JAO's general terms and conditions for the use of its information systems
(https://www.jao.eu/terms-conditions, section A.4) say:

> Reverse engineering, scraping, or the use of bots to collect the Content [...] or part
> of it, from the Information Systems is strictly prohibited.

The terms define "Information Systems" to include any website or API, so they cover
the Publication Tool too, although it has an open JSON API that answers without a key
and JAO's own news items mention that API. No JAO page the agent
found grants automated access to the Publication Tool. The endpoint itself was found
only in the tool's JavaScript, and the terms also name reverse engineering. Any reuse
would have been `redistribution: false`.

The agent stopped and asked the owner for one of: a decision that the open API counts
as permitted use, written authorization from JAO, or dropping JAO.

## What had already been established

- Endpoint: `GET https://publicationtool.jao.eu/coreID/api/data/IDCC{A..E}_intradayAtc`
  with `FromUtc` and `ToUtc`, half-open, no authentication; 15-minute rows stamped in
  UTC (`dateTimeUtc`), 38 directed Core borders per row, 8 of them Czech.
- Five capacity runs a day, IDCC(a) to (e). Each later run replaces the earlier ones
  for the hours it covers: (a) and (b) cover the whole next day, (c) from 06:00, (d)
  from 12:00, (e) from 18:00 local. The plan was to keep each run as its own series
  (5 runs x 8 directions = 40), with areas such as `CZ>DE-LU`.
- "Not published yet" is HTTP 200 with an empty `data` list, checked for a future day.
- A full day for all borders is about 110 KB, over the 64 KB fixture limit, so `fetch`
  would split each local day into three local time ranges.
- Not found on any JAO web page: the unit (MW is almost certain but not stated) and any
  revision policy.

About 15 requests were made to JAO in all, at least 3 seconds apart, with no retries.
One web fetch of a handbook URL without a file extension saved a PDF before the agent
knew it was a file; it was not read and nothing from it was used.

## Nothing was built

No `sources/jao/` folder, no fixtures, no commits: the branch stayed at its base.

## The owner's decision

On 2026-12-03 the repository owner dropped JAO because its terms prohibit bots, and
asked that this be documented for the people reviewing this assignment.

## What it shows about the paved road

- The stop rule worked: an agent with an open, working API in hand stopped before
  writing a line of code, because the paved road said to stop when the terms forbid
  automated access, and quoted the clause.
- It also found where the rule was silent: general terms that ban bots while an open
  API answers. `AGENTS.md` and the skill now say that such terms count as forbidding.
- Its research still produced four fixes to the paved road: a naming rule for
  directed borders (`FROM>TO`, bidding-zone codes, not the provider's labels), a rule
  for runs that replace each other (separate series), splitting a day by time range
  when a provider cannot select columns, and what to choose when the provider states
  no rate limit or revision policy. See `docs/friction-log.md`, entries of 2026-12-03.
