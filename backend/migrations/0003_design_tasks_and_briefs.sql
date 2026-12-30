-- Design tasks, their model calls, process briefs and confirmations
-- (Milestone 4.4a-2).
--
-- A design task runs once. It gets one job for ever, and once it has ended
-- nothing here lets it start again: a new attempt is a new task.
--
-- Stop the API and the workers before applying this: it alters `jobs`.

create table design_tasks (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null,
    source_set_id uuid not null,  -- exactly these documents, in this order
    number integer not null check (number > 0),  -- the highest is the last
    kind text not null check (kind in ('extract_brief')),
    -- Pinned when the task is created; see the trigger below.
    model_pin json not null,
    budget json not null,
    status text not null default 'queued' check (
        status in ('queued', 'running', 'succeeded', 'failed', 'interrupted')
    ),
    failure_code text,
    attempts json,  -- what became of each reply; codes and figures only
    created_at timestamptz not null default clock_timestamp(),
    ended_at timestamptz,
    check ((status = 'failed') = (failure_code is not null)),
    check ((status in ('queued', 'running')) = (ended_at is null)),
    unique (project_id, number),
    unique (id, project_id, source_set_id),  -- target for briefs
    -- The documents belong to the same project.
    foreign key (project_id, source_set_id)
        references source_sets (project_id, id)
);

-- At most one task per project can be waiting or in progress.
create unique index design_tasks_one_active_per_project
    on design_tasks (project_id) where status in ('queued', 'running');

create function check_design_task_change() returns trigger
language plpgsql as $$
begin
    if (new.id, new.project_id, new.source_set_id, new.number, new.kind,
        new.model_pin::text, new.budget::text, new.created_at)
        is distinct from
       (old.id, old.project_id, old.source_set_id, old.number, old.kind,
        old.model_pin::text, old.budget::text, old.created_at)
    then
        raise exception 'the documents, model and budget of a task are fixed';
    end if;
    if old.status || '>' || new.status not in (
        'queued>running', 'queued>interrupted', 'running>succeeded',
        'running>failed', 'running>interrupted'
    ) then
        raise exception 'a design task cannot go from % to %',
            old.status, new.status;
    end if;
    return new;
end $$;

create trigger design_tasks_only_move_forward
    before update on design_tasks
    for each row execute function check_design_task_change();
create trigger design_tasks_are_kept
    before delete or truncate on design_tasks
    for each statement execute function reject_change();

-- What a task used is calculated from these rows. Each call can be started
-- once and ended once, so it cannot be counted twice.
create table design_task_events (
    task_id uuid not null references design_tasks,
    sequence integer not null check (sequence > 0),
    type text not null check (type in (
        'queued', 'started', 'call_started', 'call_ended',
        'succeeded', 'failed', 'interrupted'
    )),
    call_number integer check (call_number > 0),
    details json not null,
    at timestamptz not null default clock_timestamp(),
    primary key (task_id, sequence),
    unique (task_id, call_number, type),
    check ((type in ('call_started', 'call_ended')) = (call_number is not null))
);

create function check_design_task_is_active() returns trigger
language plpgsql as $$
begin
    if not exists (
        select 1 from design_tasks
        where id = new.task_id and status in ('queued', 'running')
    ) then
        raise exception 'this design task has ended';
    end if;
    return new;
end $$;

create trigger design_task_events_end_with_the_task
    before insert on design_task_events
    for each row execute function check_design_task_is_active();
create trigger design_task_events_are_append_only
    before update or delete or truncate on design_task_events
    for each statement execute function reject_change();

-- One row per revision. `brief` holds the exact text that was hashed.
create table process_briefs (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null,
    source_set_id uuid not null,
    number integer not null check (number > 0),  -- the highest is the latest
    revision integer not null check (revision > 0),  -- since the extraction
    design_task_id uuid unique,  -- a task gives at most one brief
    previous_id uuid unique,  -- a brief has at most one successor
    brief_sha256 text not null,
    brief json not null,
    created_at timestamptz not null default clock_timestamp(),
    check (encode(sha256(convert_to(brief::text, 'UTF8')), 'hex')
        = brief_sha256),
    -- Extracted by a task, or decided by the owner from an earlier revision.
    check (num_nonnulls(design_task_id, previous_id) = 1),
    check ((revision = 1) = (previous_id is null)),
    unique (project_id, number),
    unique (id, project_id, source_set_id),
    unique (id, brief_sha256),
    -- Same project and same documents as whatever it came from.
    foreign key (design_task_id, project_id, source_set_id)
        references design_tasks (id, project_id, source_set_id),
    foreign key (previous_id, project_id, source_set_id)
        references process_briefs (id, project_id, source_set_id)
);

create trigger process_briefs_are_immutable
    before update or delete or truncate on process_briefs
    for each statement execute function reject_change();

create table brief_confirmations (
    brief_id uuid primary key,
    brief_sha256 text not null,
    confirmed_at timestamptz not null,
    foreign key (brief_id, brief_sha256)
        references process_briefs (id, brief_sha256)
);

create trigger brief_confirmations_are_immutable
    before update or delete or truncate on brief_confirmations
    for each statement execute function reject_change();

-- A job is now for a run or for a design task. Nothing changes for runs.
alter table jobs
    alter column run_id drop not null,
    -- Unique without a condition: a task is never queued a second time.
    add column design_task_id uuid unique references design_tasks,
    add constraint jobs_have_one_subject
        check (num_nonnulls(run_id, design_task_id) = 1);

create function check_design_job_change() returns trigger
language plpgsql as $$
begin
    if (new.id, new.run_id, new.design_task_id)
        is distinct from (old.id, old.run_id, old.design_task_id)
        or old.status || '>' || new.status not in (
            'queued>claimed', 'queued>abandoned',
            'claimed>done', 'claimed>abandoned'
        )
    then
        raise exception 'a design job is claimed once and never reopened';
    end if;
    return new;
end $$;

create trigger design_jobs_only_move_forward
    before update on jobs for each row
    when (old.design_task_id is not null or new.design_task_id is not null)
    execute function check_design_job_change();
create trigger design_jobs_are_kept
    before delete on jobs for each row
    when (old.design_task_id is not null)
    execute function reject_change();

alter table design_tasks enable row level security;
alter table design_task_events enable row level security;
alter table process_briefs enable row level security;
alter table brief_confirmations enable row level security;
