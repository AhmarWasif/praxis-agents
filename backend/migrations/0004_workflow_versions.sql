-- Workflow designs, versions, reviews, approvals and their runs
-- (Milestone 4.4a-3).
--
-- Approving a version approves a design. It permits no external action.
--
-- Stop the API and the workers before applying this: older workers would
-- misread the new kind of design task.

-- --- Design tasks: what a design is made from --------------------------------

alter table brief_confirmations add unique (brief_id, brief_sha256);

alter table design_tasks
    drop constraint design_tasks_kind_check,
    add constraint design_tasks_kind_check
        check (kind in ('extract_brief', 'design_workflow')),
    add column brief_id uuid,
    add column brief_sha256 text,
    -- The exact tools and platform limits, as the text that was hashed.
    add column constraints json,
    add column constraints_sha256 text,
    -- Open questions the owner chose to leave unanswered. Answers nothing.
    add column acknowledged_question_ids text[],
    add constraint design_tasks_context_fits_kind check (
        num_nonnulls(brief_id, brief_sha256, constraints, constraints_sha256,
            acknowledged_question_ids)
        = case kind when 'design_workflow' then 5 else 0 end
    ),
    add constraint design_tasks_constraints_match_hash check (
        encode(sha256(convert_to(constraints::text, 'UTF8')), 'hex')
        = constraints_sha256
    ),
    add constraint design_tasks_version_target
        unique (id, project_id, brief_sha256, constraints_sha256),
    -- The brief belongs to the same project and the same documents ...
    add constraint design_tasks_brief_fkey
        foreign key (brief_id, project_id, source_set_id)
        references process_briefs (id, project_id, source_set_id),
    -- ... and exactly this revision was confirmed.
    add constraint design_tasks_confirmation_fkey
        foreign key (brief_id, brief_sha256)
        references brief_confirmations (brief_id, brief_sha256);

create function check_design_context_change() returns trigger
language plpgsql as $$
begin
    if (new.brief_id, new.brief_sha256, new.constraints::text,
        new.constraints_sha256, new.acknowledged_question_ids)
        is distinct from
       (old.brief_id, old.brief_sha256, old.constraints::text,
        old.constraints_sha256, old.acknowledged_question_ids)
    then
        raise exception 'the brief, tools and limits of a design are fixed';
    end if;
    return new;
end $$;

create trigger design_tasks_keep_their_context
    before update on design_tasks
    for each row execute function check_design_context_change();

-- --- Versions and reviews ----------------------------------------------------

create table workflow_versions (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null,
    number integer not null check (number > 0),  -- the highest is the latest
    design_task_id uuid not null unique,  -- a task gives at most one version
    brief_sha256 text not null,
    constraints_sha256 text not null,
    -- The chosen draft, and the whole record it was chosen from.
    draft_sha256 text not null,
    draft json not null,
    design_sha256 text not null,
    design json not null,
    -- Of the configuration inside the draft. Code checks that at every read.
    config_sha256 text not null,
    created_at timestamptz not null default clock_timestamp(),
    check (encode(sha256(convert_to(draft::text, 'UTF8')), 'hex')
        = draft_sha256),
    check (encode(sha256(convert_to(design::text, 'UTF8')), 'hex')
        = design_sha256),
    unique (project_id, number),
    unique (id, draft_sha256),
    foreign key (design_task_id, project_id, brief_sha256, constraints_sha256)
        references design_tasks (id, project_id, brief_sha256,
            constraints_sha256)
);

create trigger workflow_versions_are_immutable
    before update or delete or truncate on workflow_versions
    for each statement execute function reject_change();

-- Missing for a version whose review was never completed.
create table workflow_reviews (
    version_id uuid primary key,
    draft_sha256 text not null,
    review_sha256 text not null,
    review json not null,
    check (encode(sha256(convert_to(review::text, 'UTF8')), 'hex')
        = review_sha256),
    unique (version_id, draft_sha256),
    foreign key (version_id, draft_sha256)
        references workflow_versions (id, draft_sha256)
);

create trigger workflow_reviews_are_immutable
    before update or delete or truncate on workflow_reviews
    for each statement execute function reject_change();

-- --- Approval of a design, and the runs it allows ----------------------------

create table workflow_approvals (
    version_id uuid primary key,
    draft_sha256 text not null,
    -- What the owner accepted that a person must do.
    accepted_need_ids text[] not null,
    approved_at timestamptz not null default clock_timestamp(),
    -- Only a reviewed draft, and only the one that was reviewed.
    foreign key (version_id, draft_sha256)
        references workflow_reviews (version_id, draft_sha256)
);

create trigger workflow_approvals_are_immutable
    before update or delete or truncate on workflow_approvals
    for each statement execute function reject_change();

create table workflow_version_runs (
    run_id uuid primary key references runs,
    project_id uuid not null references projects,
    version_id uuid not null references workflow_approvals,
    request_id uuid not null,  -- chosen by the caller
    input_sha256 text not null,
    created_at timestamptz not null default clock_timestamp(),
    unique (project_id, request_id)
);

create index workflow_version_runs_by_version
    on workflow_version_runs (version_id);

create function check_version_run() returns trigger
language plpgsql as $$
begin
    if not exists (
        select 1 from runs r
        join workflow_snapshots s on s.id = r.snapshot_id
        join workflow_versions v on v.config_sha256 = s.config_sha256
        where r.id = new.run_id and v.id = new.version_id
        and v.project_id = new.project_id
    ) then
        raise exception 'this run does not execute that workflow version';
    end if;
    return new;
end $$;

create trigger workflow_version_runs_match_their_version
    before insert on workflow_version_runs
    for each row execute function check_version_run();
create trigger workflow_version_runs_are_immutable
    before update or delete or truncate on workflow_version_runs
    for each statement execute function reject_change();

alter table workflow_versions enable row level security;
alter table workflow_reviews enable row level security;
alter table workflow_approvals enable row level security;
alter table workflow_version_runs enable row level security;
