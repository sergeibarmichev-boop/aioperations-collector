-- aioperations.io dataset schema v1 (Build Plan section 3 + 3a)
-- Rule: rows are never deleted. Closing a job sets closed_at.
-- Run once in the Supabase SQL editor (or psql "$DATABASE_URL" -f sql/001_schema.sql).

create extension if not exists pgcrypto;

-- ---------- core: companies and jobs ----------
create table if not exists companies (
  id            bigserial primary key,
  name          text not null,
  domain        text,
  ats_type      text not null check (ats_type in ('greenhouse','lever','ashby','workable','smartrecruiters','recruitee','workday','personio','bamboohr','jazzhr','other')),
  ats_slug      text not null,
  active        boolean not null default true,      -- false = feed gone; never deleted
  source        text,                               -- how we found it: seed_list, google_jobs, manual
  first_seen    timestamptz not null default now(),
  last_seen     timestamptz,
  last_fetch_ok timestamptz,
  fetch_failures int not null default 0,
  hq_state      text,
  size_bucket   text,                               -- 1-10, 11-50, 51-200, 201-1000, 1001-5000, 5000+
  industry      text,
  funding_stage text,
  notes         text,
  unique (ats_type, ats_slug)
);

create table if not exists jobs (
  id               bigserial primary key,
  company_id       bigint not null references companies(id),
  ats_job_id       text not null,
  source_url       text,
  title            text not null,
  title_normalized text,
  role_family      text check (role_family in ('specialist','analyst','engineer','manager','lead','associate','head','agent_operator','automation_specialist','other')),
  level            text check (level in ('entry','mid','senior','manager','director')),
  employment_type  text,                            -- full_time, part_time, contract, internship, temporary
  remote           text check (remote in ('onsite','hybrid','remote')),
  location_raw     text,
  city             text,
  state            text,                            -- 2-letter US state, null if remote-US with no state
  country          text,
  us_eligible      boolean,                         -- US or remote-from-US
  pay_transparency_state boolean,                   -- CA, CO, NY, WA, IL (cleanest salary subset)
  salary_min       numeric,
  salary_max       numeric,
  salary_currency  text,
  salary_period    text,                            -- year, hour, month
  salary_source    text check (salary_source in ('posted','parsed','none')),
  tools            text[] not null default '{}',
  description_raw  text,
  description_hash text,
  posted_at        timestamptz,
  first_seen       timestamptz not null default now(),
  last_seen        timestamptz not null default now(),
  missed_runs      int not null default 0,          -- consecutive successful company fetches without this job
  closed_at        timestamptz,
  reopened_count   int not null default 0,
  prefilter_hit    text,                            -- which title rule let it in
  in_scope         boolean,
  scope_reason     text,
  confidence       numeric,
  classifier_model text,
  classifier_version text,
  classified_at    timestamptz,
  unique (company_id, ats_job_id)
);
create index if not exists jobs_open_idx on jobs (closed_at) where closed_at is null;
create index if not exists jobs_scope_idx on jobs (in_scope);

-- daily presence log: makes days-open, close rate, repost and ghost-job stats possible
create table if not exists job_snapshots (
  job_id   bigint not null references jobs(id),
  seen_at  date not null,
  status   text not null default 'open',
  primary key (job_id, seen_at)
);

-- every edit an employer makes to a posting
create table if not exists job_versions (
  id         bigserial primary key,
  job_id     bigint not null references jobs(id),
  changed_at timestamptz not null default now(),
  field      text not null,
  old_value  text,
  new_value  text
);
create index if not exists job_versions_job_idx on job_versions (job_id);

-- raw feed payload per job version (lets us re-parse later with better rules)
create table if not exists job_raw (
  id         bigserial primary key,
  job_id     bigint not null references jobs(id),
  fetched_at timestamptz not null default now(),
  payload    jsonb not null
);

-- nightly health check
create table if not exists collector_runs (
  id            bigserial primary key,
  started_at    timestamptz not null default now(),
  finished_at   timestamptz,
  companies_ok  int, companies_failed int,
  jobs_seen     int, jobs_new int, jobs_closed int, jobs_changed int,
  classified    int, classify_failed int,
  notes         jsonb
);

-- ---------- audience, employers, search ----------
create table if not exists subscribers (
  id          bigserial primary key,
  email       text not null unique,
  source_page text,
  created_at  timestamptz not null default now(),
  status      text not null default 'active'          -- active, unsubscribed, bounced (never deleted)
);

create table if not exists employer_contacts (
  id         bigserial primary key,
  company_id bigint references companies(id),
  person     text,
  role       text,
  channel    text,                                    -- linkedin, email, call
  date       date not null default current_date,
  outcome    text,
  notes      text,
  survey     jsonb                                    -- employer micro-survey answers (tier 3, item 14)
);

create table if not exists search_metrics (
  date        date not null,
  query       text not null,
  page        text not null,
  country     text not null default 'usa',
  device      text not null default 'all',
  impressions int, clicks int, ctr numeric, position numeric,
  pulled_at   timestamptz not null default now(),
  primary key (date, query, page, country, device)
);

create table if not exists keyword_metrics (
  date     date not null,
  keyword  text not null,
  country  text not null,
  volume   int, cpc numeric, kd numeric, yoy numeric,
  source   text not null default 'dataforseo',
  primary key (date, keyword, country, source)
);

create table if not exists serp_snapshots (
  id        bigserial primary key,
  date      date not null,
  keyword   text not null,
  country   text not null default 'us',
  position  int,
  url       text, domain text, title text, item_type text,
  raw       jsonb
);

-- ---------- consented data (tier 3) ----------
create table if not exists survey_responses (
  id            bigserial primary key,
  subscriber_id bigint references subscribers(id),
  asked_at      timestamptz not null default now(),
  question_key  text not null,
  answer        text
);

create table if not exists offer_reports (
  id                 bigserial primary key,
  submitted_at       timestamptz not null default now(),
  role_family text, level text, state text, remote text,
  base numeric, bonus numeric, equity_flag boolean,
  company_size_bucket text,
  email_domain_hash  text
);

create table if not exists interview_questions (
  id            bigserial primary key,
  submitted_at  timestamptz not null default now(),
  role_family   text,
  company_id    bigint references companies(id),
  question_text text not null,
  stage         text
);

-- ---------- behavior + visibility + context (tiers 4, 2) ----------
create table if not exists site_events (
  id            bigserial primary key,
  date          timestamptz not null default now(),
  job_id        bigint references jobs(id),
  event         text not null,                         -- view, apply_click
  referrer_type text
);

create table if not exists ai_visibility (
  id       bigserial primary key,
  date     date not null,
  engine   text not null,                              -- chatgpt, claude, perplexity, google_ai_overview
  prompt   text not null,
  cited    boolean, position int, snippet text
);

create table if not exists context_series (
  id     bigserial primary key,
  date   date not null,
  source text not null,
  metric text not null,
  value  numeric,
  url    text
);

-- ---------- never delete ----------
create or replace function forbid_delete() returns trigger language plpgsql as $$
begin
  raise exception 'Rows in % are never deleted (project rule). Set a status/closed_at instead.', tg_table_name;
end $$;

do $$
declare t text;
begin
  foreach t in array array['companies','jobs','job_snapshots','job_versions','job_raw','collector_runs',
    'subscribers','employer_contacts','search_metrics','keyword_metrics','serp_snapshots','survey_responses',
    'offer_reports','interview_questions','site_events','ai_visibility','context_series']
  loop
    execute format('drop trigger if exists %I_no_delete on %I', t, t);
    execute format('create trigger %I_no_delete before delete on %I for each statement execute function forbid_delete()', t, t);
  end loop;
end $$;

-- Supabase exposes tables over its public API; keep everything private until the site needs a read view.
do $$
declare t text;
begin
  for t in select tablename from pg_tables where schemaname = 'public' loop
    execute format('alter table %I enable row level security', t);
  end loop;
end $$;

-- handy view: the open, in-scope board
create or replace view open_jobs with (security_invoker = on) as
select j.*, c.name as company_name, c.domain as company_domain,
       (current_date - j.first_seen::date) as days_open
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null and j.in_scope is true and j.us_eligible is not false;
