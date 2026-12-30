-- No operator may settle a write that could still arrive (Milestone 5.2b).
--
--   not_sent      the worker itself established that it did not send
--   not_observed  the sending process is gone and the effect was absent at least
--                 15 minutes later. Not proof that it never happened.
--
-- A write may still be found after either its run ended or it was "not
-- observed". action_history keeps every step, also those.
--
-- Stop the API and the workers before applying this.

alter table action_records
    -- Which process was about to send. Null: unknown, so never "gone".
    add column sender json,
    add column sender_gone_at timestamptz,
    drop constraint action_records_status_check,
    drop constraint action_records_check,
    drop constraint action_records_check1,
    add constraint action_records_status_check check (
        status in ('sending', 'uncertain', 'performed', 'not_performed',
            'not_sent', 'not_observed')
    ),
    add constraint action_records_settled_check check (
        (status in ('sending', 'uncertain')) = (settled_at is null)
    ),
    add constraint action_records_result_check check (
        (result is null) = (settled_at is null)
    );

create or replace function check_action_change() returns trigger
language plpgsql as $$
begin
    if (new.action_id, new.started_at, new.sender::text)
        is distinct from (old.action_id, old.started_at, old.sender::text)
    then
        raise exception 'the record of an action cannot be rewritten';
    end if;
    if new.sender_gone_at is distinct from old.sender_gone_at and (
        old.sender_gone_at is not null
        or old.sender is null
        or old.status <> 'uncertain'
        or new.status <> old.status
        or new.sender_gone_at > clock_timestamp()
    ) then
        raise exception 'this sender cannot be marked as gone';
    end if;
    if new.status = old.status then
        if (new.result::text, new.settled_at)
            is distinct from (old.result::text, old.settled_at)
        then
            raise exception 'the record of an action cannot be rewritten';
        end if;
        return new;
    end if;
    if not (
        (old.status = 'sending' and new.status in
            ('uncertain', 'performed', 'not_performed', 'not_sent'))
        or (old.status = 'uncertain' and new.status in
            ('performed', 'not_performed', 'not_sent', 'not_observed'))
        -- A late write that was found after all.
        or (old.status = 'not_observed' and new.status = 'performed')
    ) then
        raise exception 'an action cannot go from % to %',
            old.status, new.status;
    end if;
    if new.status = 'not_observed' and (
        old.sender_gone_at is null
        or clock_timestamp() < old.sender_gone_at + interval '15 minutes'
    ) then
        raise exception 'the write could still arrive';
    end if;
    return new;
end $$;

create table action_history (
    id bigint generated always as identity primary key,
    action_id uuid not null references action_records,
    event text not null check (
        event in ('sending', 'uncertain', 'performed', 'not_performed',
            'not_sent', 'not_observed', 'sender_gone', 'not_seen')
    ),
    run_status text,  -- at that moment; "failed" or "succeeded": it had ended
    result json,
    at timestamptz not null default clock_timestamp()
);

create index action_history_by_action on action_history (action_id, id);

-- What is known about records made before this migration.
insert into action_history (action_id, event, result, at)
select action_id, status, result, coalesce(settled_at, started_at)
from action_records;

create trigger action_history_is_kept
    before update or delete or truncate on action_history
    for each statement execute function reject_change();

-- Written by the database, so that no change can be left out.
create function log_action_change() returns trigger language plpgsql as $$
declare
    happened text;
begin
    if tg_op = 'INSERT' or new.status <> old.status then
        happened := new.status;
    elsif new.sender_gone_at is distinct from old.sender_gone_at then
        happened := 'sender_gone';
    else
        return null;
    end if;
    insert into action_history (action_id, event, run_status, result)
    select new.action_id, happened, r.status, new.result
    from approvals a join runs r on r.id = a.run_id
    where a.action_id = new.action_id;
    return null;
end $$;

create trigger action_records_are_logged
    after insert or update on action_records
    for each row execute function log_action_change();

alter table action_history enable row level security;
