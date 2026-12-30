-- An owner's edit of a workflow, waiting for its review (Milestone 4.4a-4).
--
-- The edit is stored with the task that reviews it. The result is an ordinary
-- workflow version, so reviews, approvals and runs work as before.
--
-- Stop the API and the workers before applying this: older workers would
-- misread the new kind of design task.

alter table workflow_versions add unique (id, project_id);

alter table design_tasks
    drop constraint design_tasks_kind_check,
    add constraint design_tasks_kind_check check (
        kind in ('extract_brief', 'design_workflow', 'review_edit')
    ),
    drop constraint design_tasks_context_fits_kind,
    add constraint design_tasks_context_fits_kind check (
        num_nonnulls(brief_id, brief_sha256, constraints, constraints_sha256,
            acknowledged_question_ids)
        = case kind when 'extract_brief' then 0 else 5 end
    ),
    add column base_version_id uuid,  -- the version that was edited
    add column edit json,  -- the exact text that was hashed
    add column edit_sha256 text,
    add constraint design_tasks_edit_fits_kind check (
        num_nonnulls(base_version_id, edit, edit_sha256)
        = case kind when 'review_edit' then 3 else 0 end
    ),
    add constraint design_tasks_edit_matches_hash check (
        encode(sha256(convert_to(edit::text, 'UTF8')), 'hex') = edit_sha256
    ),
    -- The edited version belongs to the same project.
    add constraint design_tasks_base_version_fkey
        foreign key (base_version_id, project_id)
        references workflow_versions (id, project_id);

create function check_design_edit_change() returns trigger
language plpgsql as $$
begin
    if (new.base_version_id, new.edit::text, new.edit_sha256)
        is distinct from
       (old.base_version_id, old.edit::text, old.edit_sha256)
    then
        raise exception 'the edit that a task reviews is fixed';
    end if;
    return new;
end $$;

create trigger design_tasks_keep_their_edit
    before update on design_tasks
    for each row execute function check_design_edit_change();
