-- 015: nearby job titles, tracked apart from the AI operations dataset (Sam approved Dec 22 2026).
-- Forward deployed engineer, AI implementation, AI enablement, AI automation, applied AI: see collector/nearby.py.
-- Own tables on purpose: nothing here is read by scope.py, history.py, the Hiring Index, the salary pages or the
-- site feed, so the headline numbers cannot move. Only new tables, so no lock on companies or jobs is needed
-- beyond the foreign-key check. Safe to run twice.
set lock_timeout = '5s';

create table if not exists nearby_jobs (
  id               bigserial primary key,
  company_id       bigint not null references companies(id),
  ats_job_id       text not null,
  group_key        text not null,                   -- forward_deployed, ai_implementation, ai_enablement, ai_automation, applied_ai
  fit              text not null check (fit in ('role','adjacent')),  -- adjacent = names the group but is another job (its recruiter, its product manager)
  rules_version    text not null,
  title            text not null,
  source_url       text,
  location_raw     text,
  city             text,
  state            text,
  country          text,
  remote           text,
  us_eligible      boolean,                         -- null = the location does not say; counted separately, never as US
  employment_type  text,
  salary_min       numeric,
  salary_max       numeric,
  salary_currency  text,
  salary_period    text,
  salary_source    text,
  tools            text[] not null default '{}',
  description_raw  text,
  description_hash text,
  posted_at        timestamptz,
  first_seen       timestamptz not null default now(),
  last_seen        timestamptz not null default now(),
  missed_runs      int not null default 0,
  closed_at        timestamptz,
  reopened_count   int not null default 0,
  unique (company_id, ats_job_id)
);
create index if not exists nearby_jobs_open_idx on nearby_jobs (group_key) where closed_at is null;

create table if not exists nearby_snapshots (
  job_id  bigint not null references nearby_jobs(id),
  seen_at date not null,
  primary key (job_id, seen_at)
);

create table if not exists nearby_versions (
  id         bigserial primary key,
  job_id     bigint not null references nearby_jobs(id),
  changed_at timestamptz not null default now(),
  field      text not null,
  old_value  text,
  new_value  text
);
create index if not exists nearby_versions_job_idx on nearby_versions (job_id);

-- Which title rules each board was last read with. When the rules change, the board's saved ETag is ignored
-- once; otherwise an unchanged board (304) would never show its jobs in a newly added group.
create table if not exists nearby_boards (
  company_id    bigint primary key references companies(id),
  rules_version text not null,
  read_at       timestamptz not null default now()
);

-- Days filled from a file (collector.nearby scan + import) instead of the nightly run, with their coverage.
create table if not exists nearby_imports (
  id           bigserial primary key,
  seen_at      date not null,
  imported_at  timestamptz not null default now(),
  source       text not null,
  boards_ok    int, boards_failed int, jobs int, unknown_boards int
);

-- Frozen daily numbers per group. Not daily_stats, so no existing reader can pick them up by accident.
create table if not exists nearby_daily (
  date          date not null,
  group_key     text not null,
  metric        text not null,
  dim           text not null default '',
  value         numeric,
  n             int,
  rules_version text not null,
  computed_at   timestamptz not null default now(),
  primary key (date, group_key, metric, dim)
);

do $$
declare t text;
begin
  foreach t in array array['nearby_jobs','nearby_snapshots','nearby_versions','nearby_boards','nearby_imports','nearby_daily'] loop
    execute format('alter table %I enable row level security', t);
    execute format('drop trigger if exists %I_no_delete on %I', t, t);
    execute format('create trigger %I_no_delete before delete on %I for each statement execute function forbid_delete()', t, t);
  end loop;
end $$;
