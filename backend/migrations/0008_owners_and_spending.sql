-- Who owns what, who decided what, and what Claude cost (Milestones 6.5, 6.6).
--
-- The API names the signed-in person once per connection, in the setting
-- `praxis.owner`. New rows take their owner from there, never from a request.
-- Rows from before this migration belong to the holder of the local token, who
-- was the only one who could have made them.

create function current_owner() returns text language sql stable as $$
    select coalesce(nullif(current_setting('praxis.owner', true), ''),
        'local-api-token')
$$;

alter table projects
    add column owner_id text not null default current_owner()
        check (owner_id <> '');
create index projects_by_owner on projects (owner_id);

-- A run of its own, not only through its project: it exists for a moment before
-- it is linked, and a raw run of developer mode has no project.
alter table runs
    add column owner_id text not null default current_owner()
        check (owner_id <> '');
create index runs_by_owner on runs (owner_id);

create function reject_owner_change() returns trigger language plpgsql as $$
begin
    raise exception 'the owner of a run is fixed';
end $$;
create trigger run_owners_are_immutable
    before update on runs for each row
    when (new.owner_id is distinct from old.owner_id)
    execute function reject_owner_change();

alter table brief_confirmations
    add column confirmed_by text not null default current_owner();
alter table workflow_approvals
    add column approved_by text not null default current_owner();

-- Every paid call reserves the most it can cost before it is sent, and is
-- settled at what it did cost. One that is never settled counts in full.
create table model_spending (
    id bigint generated always as identity primary key,
    purpose text not null check (purpose in ('run', 'design')),
    model text not null,
    reserved_usd numeric(12, 6) not null check (reserved_usd > 0),
    actual_usd numeric(12, 6) check (actual_usd >= 0),
    created_at timestamptz not null default clock_timestamp(),
    settled_at timestamptz,
    check ((actual_usd is null) = (settled_at is null))
);
create index model_spending_by_time on model_spending (created_at);

create function check_spending_change() returns trigger language plpgsql as $$
begin
    if old.settled_at is not null
        or (new.id, new.purpose, new.model, new.reserved_usd, new.created_at)
            is distinct from
           (old.id, old.purpose, old.model, old.reserved_usd, old.created_at)
    then
        raise exception 'a paid call is settled once and never rewritten';
    end if;
    return new;
end $$;
create trigger model_spending_is_settled_once
    before update on model_spending
    for each row execute function check_spending_change();
create trigger model_spending_is_kept
    before delete or truncate on model_spending
    for each statement execute function reject_change();

-- One row. While `paused`, no paid call is made. Only an operator changes it.
create table spending_switch (
    only_row boolean primary key default true check (only_row),
    paused boolean not null default false,
    changed_at timestamptz not null default clock_timestamp()
);
insert into spending_switch default values;

-- Guests of the public demo. The session number itself is never stored.
create table guest_sessions (
    id text primary key check (id ~ '^guest:[0-9a-f]{64}$'),
    created_at timestamptz not null default clock_timestamp()
);

alter table model_spending enable row level security;
alter table spending_switch enable row level security;
alter table guest_sessions enable row level security;
