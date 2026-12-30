-- Projects, their documents and the ordered sets of documents that designs are
-- based on (Milestone 4.4a-1).
--
-- Rows here are only ever added. Choosing other documents adds a source set.
--
-- Every write to a project first locks its row in `projects`. Links between
-- tables repeat the project ID, so that the database itself refuses a source
-- set holding another project's document.

create table projects (
    id uuid primary key default gen_random_uuid(),
    name text not null check (name <> ''),
    objective text not null check (objective <> ''),
    created_at timestamptz not null default now()
);

create table documents (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null references projects,
    name text not null,  -- for display only
    kind text not null check (kind in ('pdf', 'docx', 'markdown', 'text')),
    origin text not null check (origin in ('upload', 'paste')),
    size_bytes integer not null check (size_bytes between 1 and 5000000),
    content_sha256 text not null check (content_sha256 ~ '^[0-9a-f]{64}$'),
    -- Extractor, sections and flags. `json` keeps the text exactly.
    extraction json not null,
    created_at timestamptz not null default clock_timestamp(),
    -- Targets for the links below.
    unique (project_id, id),
    unique (id, content_sha256, size_bytes)
);

-- Apart from `documents`, so that listing documents never reads the files.
create table document_files (
    document_id uuid primary key,
    content_sha256 text not null,
    size_bytes integer not null,
    content bytea not null,
    foreign key (document_id, content_sha256, size_bytes)
        references documents (id, content_sha256, size_bytes),
    -- The bytes are really those of the document.
    check (octet_length(content) = size_bytes),
    check (encode(sha256(content), 'hex') = content_sha256)
);

create table source_sets (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null references projects,
    revision integer not null check (revision > 0),  -- the highest is current
    fingerprint text not null check (fingerprint ~ '^[0-9a-f]{64}$'),
    created_at timestamptz not null default clock_timestamp(),
    unique (project_id, revision),
    unique (project_id, id)
);

create table source_set_documents (
    project_id uuid not null,
    source_set_id uuid not null,
    position integer not null check (position between 1 and 5),
    document_id uuid not null,
    primary key (source_set_id, position),
    unique (source_set_id, document_id),
    -- Both sides belong to the same project.
    foreign key (project_id, source_set_id)
        references source_sets (project_id, id),
    foreign key (project_id, document_id)
        references documents (project_id, id)
);

create trigger projects_are_immutable
    before update or delete or truncate on projects
    for each statement execute function reject_change();
create trigger documents_are_immutable
    before update or delete or truncate on documents
    for each statement execute function reject_change();
create trigger document_files_are_immutable
    before update or delete or truncate on document_files
    for each statement execute function reject_change();
create trigger source_sets_are_immutable
    before update or delete or truncate on source_sets
    for each statement execute function reject_change();
create trigger source_set_documents_are_immutable
    before update or delete or truncate on source_set_documents
    for each statement execute function reject_change();

alter table projects enable row level security;
alter table documents enable row level security;
alter table document_files enable row level security;
alter table source_sets enable row level security;
alter table source_set_documents enable row level security;
