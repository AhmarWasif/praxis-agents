-- Pausing for the owner's approval of one exact write (Milestones 5.1, 5.2).
--
-- The rules that matter most are repeated here, below the application: an
-- approval belongs to one unchangeable action, cannot be given or used after
-- it expires, and can be used once.
--
-- Stop the API and the workers before applying this: older workers do not know
-- the new run status.

alter table runs
    drop constraint runs_status_check,
    add constraint runs_status_check check (
        status in ('queued', 'running', 'awaiting_approval', 'interrupted',
            'succeeded', 'failed')
    );

create table approvals (
    action_id uuid primary key,
    run_id uuid not null references runs,
    -- The exact text the owner is shown, and its hash. It names the run, the
    -- workflow version, the tool, the repository, every argument and the expiry.
    action json not null,
    action_sha256 text not null check (
        encode(sha256(convert_to(action::text, 'UTF8')), 'hex') = action_sha256
    ),
    expires_at timestamptz not null,
    status text not null default 'pending' check (
        -- 'void': the run ended before the approval was used.
        status in ('pending', 'approved', 'rejected', 'used', 'expired', 'void')
    ),
    requested_at timestamptz not null default clock_timestamp(),
    decided_at timestamptz,
    decided_by text,
    used_at timestamptz,
    check ((action ->> 'action_id')::uuid = action_id),
    check ((action ->> 'run_id')::uuid = run_id),
    check ((action ->> 'expires_at')::timestamptz = expires_at),
    check ((decided_at is null) = (decided_by is null)),
    check (status not in ('approved', 'rejected', 'used') or decided_at is not null),
    check ((status = 'used') = (used_at is not null))
);

-- A run waits for one action at a time.
create unique index approvals_one_open_per_run on approvals (run_id)
    where status in ('pending', 'approved');
create index approvals_by_run on approvals (run_id, requested_at);
create index approvals_waiting on approvals (expires_at)
    where status = 'pending';

create function check_approval_insert() returns trigger language plpgsql as $$
begin
    if new.status <> 'pending' then
        raise exception 'a new approval is always pending';
    end if;
    return new;
end $$;

create trigger approvals_start_pending
    before insert on approvals
    for each row execute function check_approval_insert();

create function check_approval_change() returns trigger language plpgsql as $$
begin
    if (new.action_id, new.run_id, new.action::text, new.action_sha256,
        new.expires_at, new.requested_at)
        is distinct from
       (old.action_id, old.run_id, old.action::text, old.action_sha256,
        old.expires_at, old.requested_at)
    then
        raise exception 'the action of an approval is fixed';
    end if;
    if not (
        (old.status = 'pending'
            and new.status in ('approved', 'rejected', 'expired', 'void'))
        or (old.status = 'approved'
            and new.status in ('used', 'expired', 'void'))
    ) then
        raise exception 'an approval cannot go from % to %',
            old.status, new.status;
    end if;
    if old.decided_at is not null
        and (new.decided_at, new.decided_by)
            is distinct from (old.decided_at, old.decided_by)
    then
        raise exception 'a decision is final';
    end if;
    if new.status in ('approved', 'used')
        and clock_timestamp() >= old.expires_at
    then
        raise exception 'the approval has expired';
    end if;
    return new;
end $$;

create trigger approvals_change_by_the_rules
    before update on approvals
    for each row execute function check_approval_change();

create trigger approvals_are_kept
    before delete or truncate on approvals
    for each statement execute function reject_change();

-- What became of each approved write. The row is made in the same transaction
-- that uses up the approval, before anything is sent.
create table action_records (
    action_id uuid primary key references approvals,
    status text not null default 'sending' check (
        status in ('sending', 'uncertain', 'performed', 'not_performed')
    ),
    result json,  -- what was read back, or why it was refused
    started_at timestamptz not null default clock_timestamp(),
    settled_at timestamptz,
    check ((status in ('performed', 'not_performed')) = (settled_at is not null)),
    check ((result is null) = (settled_at is null))
);

create function check_action_insert() returns trigger language plpgsql as $$
begin
    if new.status <> 'sending' or not exists (
        select from approvals
        where action_id = new.action_id and status = 'used'
    ) then
        raise exception 'only an approved action can be sent';
    end if;
    return new;
end $$;

create trigger action_records_need_an_approval
    before insert on action_records
    for each row execute function check_action_insert();

create function check_action_change() returns trigger language plpgsql as $$
begin
    if (new.action_id, new.started_at)
        is distinct from (old.action_id, old.started_at)
        or not (
            (old.status = 'sending'
                and new.status in ('uncertain', 'performed', 'not_performed'))
            or (old.status = 'uncertain'
                and new.status in ('performed', 'not_performed'))
        )
    then
        raise exception 'the record of an action cannot be rewritten';
    end if;
    return new;
end $$;

create trigger action_records_change_by_the_rules
    before update on action_records
    for each row execute function check_action_change();

create trigger action_records_are_kept
    before delete or truncate on action_records
    for each statement execute function reject_change();

-- The sandbox's stand-in for the outside world. It has no links to the tables
-- above and allows repeats, so that a write sent twice would be visible here.
create table sandbox_effects (
    id bigint generated always as identity primary key,
    run_id uuid not null,
    tool_id text not null,
    issue_number integer not null,
    content json not null,
    created_at timestamptz not null default clock_timestamp()
);

create index sandbox_effects_by_run on sandbox_effects (run_id, id);

alter table approvals enable row level security;
alter table action_records enable row level security;
alter table sandbox_effects enable row level security;
