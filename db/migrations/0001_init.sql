create extension if not exists timescaledb;

create table series (
    id         bigint generated always as identity primary key,
    source     text not null,
    dataset    text not null,
    area       text not null,
    variable   text not null,
    unit       text not null,
    resolution interval not null,
    unique (source, dataset, area, variable)
);

create table ingest_run (
    id            bigint generated always as identity primary key,
    source        text not null,
    dataset       text not null,
    kind          text not null check (kind in ('scheduled', 'backfill', 'reparse')),
    outcome       text check (outcome in ('ok', 'empty', 'failed')),
    window_start  timestamptz not null,
    window_end    timestamptz not null,
    started_at    timestamptz not null default clock_timestamp(),
    finished_at   timestamptz,
    rows_parsed   integer,
    rows_inserted integer,
    error         text
);

create table observation (
    series_id           bigint not null references series (id),
    delivery_start      timestamptz not null,
    known_at            timestamptz not null,
    value               double precision,
    source_published_at timestamptz,
    backfilled          boolean not null default false,
    raw_ref             text not null,
    run_id              bigint not null references ingest_run (id),
    primary key (series_id, delivery_start, known_at)
);

-- Apache edition: hypertables only, no compression or retention policies.
select create_hypertable('observation', 'delivery_start', chunk_time_interval => interval '30 days');

create view observation_latest as
select distinct on (series_id, delivery_start) *
from observation
order by series_id, delivery_start, known_at desc;

-- A row's effective time is coalesce(source_published_at, known_at); it is visible
-- when that is <= ts. With include_backfilled, rows that are backfilled and have no
-- source_published_at are also visible whatever ts is (the caller accepts look-ahead
-- risk). Per (series_id, delivery_start) the visible row with the greatest known_at wins.
create function observation_as_of(ts timestamptz, include_backfilled boolean default false)
returns setof observation
language sql stable as $$
    select distinct on (series_id, delivery_start) *
    from observation
    where coalesce(source_published_at, known_at) <= ts
       or (include_backfilled and backfilled and source_published_at is null)
    order by series_id, delivery_start, known_at desc
$$;
