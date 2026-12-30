-- Runs, their events and the job queue (Milestone 3.5).
--
-- Applied by `python -m praxis.db.migrate`, which first selects the schema, so
-- names here have no prefix. Never edit this file once it has been applied:
-- add a new one.
--
-- Documents are `json`, not `jsonb`: it keeps text exactly, including the
-- \u0000 character that jsonb refuses. We never query inside them.

create function reject_change() returns trigger language plpgsql as $$
begin
    raise exception '% rows cannot be changed or deleted', tg_table_name;
end $$;

create table workflow_snapshots (
    id uuid primary key default gen_random_uuid(),
    config_sha256 text not null unique,
    config json not null,
    created_at timestamptz not null default now()
);

create trigger workflow_snapshots_are_immutable
    before update or delete or truncate on workflow_snapshots
    for each statement execute function reject_change();

create table runs (
    id uuid primary key,
    snapshot_id uuid not null references workflow_snapshots,
    -- Pinned when the run is created; see the trigger below.
    model_pin json not null,
    tool_mode text check (tool_mode in ('sandbox', 'live')),
    tool_resource text,
    -- Copied from the checkpoint by the same save, for queries only.
    status text not null check (
        status in ('queued', 'running', 'interrupted', 'succeeded', 'failed')
    ),
    active_role text,
    -- Private: includes tool results and provider continuation data.
    checkpoint json not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check ((tool_mode is null) = (tool_resource is null))
);

create function reject_pin_change() returns trigger language plpgsql as $$
begin
    if (new.id, new.snapshot_id, new.model_pin::text,
        new.tool_mode, new.tool_resource)
        is distinct from
       (old.id, old.snapshot_id, old.model_pin::text,
        old.tool_mode, old.tool_resource)
    then
        raise exception 'the workflow, model and tool scope of a run are fixed';
    end if;
    return new;
end $$;

create trigger run_pins_are_immutable
    before update on runs
    for each row execute function reject_pin_change();

create table run_events (
    run_id uuid not null references runs,
    sequence integer not null check (sequence > 0),
    type text not null,
    step integer not null,
    role text,
    details json not null,
    at timestamptz not null,
    primary key (run_id, sequence)
);

create trigger run_events_are_append_only
    before update or delete or truncate on run_events
    for each statement execute function reject_change();

create table jobs (
    id bigint generated always as identity primary key,  -- queue order
    run_id uuid not null references runs,
    status text not null default 'queued' check (
        status in ('queued', 'claimed', 'done', 'abandoned')
    ),
    -- Proves ownership of the run. A new one is made for every claim.
    claim_token uuid unique,
    claimed_by text,
    claimed_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz not null default now(),
    check ((status = 'queued') = (claim_token is null))
);

-- At most one job per run can be waiting or in progress.
create unique index jobs_one_active_per_run on jobs (run_id)
    where status in ('queued', 'claimed');

-- A second barrier behind the private schema: with no policies, only the
-- owner of the tables can read or write them.
alter table schema_migrations enable row level security;
alter table workflow_snapshots enable row level security;
alter table runs enable row level security;
alter table run_events enable row level security;
alter table jobs enable row level security;
