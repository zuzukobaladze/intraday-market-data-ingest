-- The manifest's freshness per series (written by sync_series), and how stale each
-- series is: the time since a new value was last learned. Read by the SQL exporter for
-- the IngestSeriesStale alert.
alter table series add column freshness interval;

-- age_seconds is null for a series with no rows (no sample, so no staleness alert; the
-- CronJob alert covers a dataset that never loaded).
-- shortcut: the newest known_at is looked up in chunks whose delivery_start is in the
-- last 31 days (rows learned now describe recent periods: lookback and lookahead are
-- days); only a series with nothing in that window scans all its chunks. Add a
-- per-series last_known_at column, kept by load_observations, when the scrape slows
-- (many chunks, or many long-stale series).
create view series_staleness as
select s.source, s.dataset, s.area, s.variable,
       extract(epoch from now() - coalesce(
           (select max(o.known_at) from observation o
             where o.series_id = s.id and o.delivery_start > now() - interval '31 days'),
           (select max(o.known_at) from observation o where o.series_id = s.id)
       ))::double precision as age_seconds,
       extract(epoch from s.freshness)::double precision as target_seconds
from series s;
