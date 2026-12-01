-- A row's effective time is coalesce(source_published_at, known_at); it is strictly
-- visible when that is <= ts. Per (series_id, delivery_start) the strictly visible row
-- with the greatest known_at wins (unchanged from 0002).
-- include_backfilled = false: strict point-in-time, nothing else is returned.
-- include_backfilled = true: a key with no strictly visible row is filled with its
-- EARLIEST-known row without a publication time, whether or not it is flagged
-- backfilled. This closes the seams at go-live and after outages: a scheduled run
-- loads its lookback with known_at = now and backfilled = false, and a later backfill
-- of those days inserts nothing because the value did not change.
-- The opt-in is for research on history the system did not witness. It is NOT
-- point-in-time safe: it shows values that were not known at ts. Rows known at or
-- before ts always win over gap-fill.
create or replace function observation_as_of(ts timestamptz, include_backfilled boolean default false)
returns setof observation
language sql stable as $$
    select distinct on (series_id, delivery_start) *
    from observation
    where coalesce(source_published_at, known_at) <= ts
       or (include_backfilled and source_published_at is null)
    order by series_id, delivery_start,
             (coalesce(source_published_at, known_at) <= ts) desc,
             case when coalesce(source_published_at, known_at) <= ts then known_at end
                 desc nulls last,
             known_at
$$;
