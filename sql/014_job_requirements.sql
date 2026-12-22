-- Dec 20 2026 work order, C10: requirements of each in-scope posting in a standard shape.
-- One row per extraction (append-only, never deleted); job_requirements_current = latest per job.
set lock_timeout = '5s';
create table if not exists job_requirements (
  id                 bigserial primary key,
  job_id             bigint not null references jobs(id),
  description_hash   text,            -- which version of the posting text was read
  years_min          numeric,         -- minimum years of experience asked for
  years_max          numeric,
  degree             text check (degree in ('none', 'associate', 'bachelor', 'master', 'phd', 'not_stated')),
  degree_required    boolean,         -- false when "or equivalent experience"
  certifications     text[],
  must_have_tools    text[],
  nice_to_have_tools text[],
  skills             jsonb,           -- [{"name": "...", "must": true, "esco": "http://data.europa.eu/esco/skill/..."}]
  reports_to         text,            -- title of the manager, when stated
  team_signal        text check (team_signal in ('first_hire', 'new_team', 'growing_team', 'existing_team', 'not_stated')),
  team_evidence      text,            -- the words in the posting that support team_signal
  model              text not null,
  version            text not null,
  cost_usd           numeric,
  extracted_at       timestamptz not null default now()
);
create index if not exists job_requirements_job on job_requirements (job_id, extracted_at desc);
alter table job_requirements enable row level security;
drop trigger if exists job_requirements_no_delete on job_requirements;
create trigger job_requirements_no_delete before delete on job_requirements
  for each statement execute function forbid_delete();

create or replace view job_requirements_current as
select distinct on (job_id) * from job_requirements order by job_id, extracted_at desc;
