-- A row's effective time is coalesce(source_published_at, known_at); it is strictly
-- visible when that is <= ts. Per (series_id, delivery_start) the strictly visible row
-- with the greatest known_at wins. This is deliberate even when it is not the row with
-- the latest publication time: the most recently fetched visible row is the system's
-- latest view of the source.
-- Only for keys with no strictly visible row, and only when include_backfilled is true,
-- rows with backfilled = true and source_published_at is null are used instead (greatest
-- known_at among them). Opting in fills gaps; it never overrides what the system really
-- knew at ts.
create or replace function observation_as_of(ts timestamptz, include_backfilled boolean default false)
returns setof observation
language sql stable as $$
    select distinct on (series_id, delivery_start) *
    from observation
    where coalesce(source_published_at, known_at) <= ts
       or (include_backfilled and backfilled and source_published_at is null)
    order by series_id, delivery_start,
             (coalesce(source_published_at, known_at) <= ts) desc, known_at desc
$$;
