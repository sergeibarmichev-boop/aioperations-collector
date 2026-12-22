-- Dec 19 2026: history and trend data (time to fill, pay changes, tools over time, repeat hirers,
-- share of each company's openings). Additive only; rows are never deleted.
-- Apply with the db-migrate workflow: file = sql/004_history.sql

-- One row per company per day its feed was read successfully: how many jobs the company had open in
-- total. This is the denominator for "AI operations jobs as a share of all openings", which cannot be
-- rebuilt later if it is not recorded on the day.
create table if not exists company_snapshots (
  company_id     bigint not null references companies(id),
  seen_at        date not null,
  total_jobs     int,             -- every open posting on the board (null when the feed is searched, not listed: Workday)
  us_jobs        int,             -- of those, US or remote-US by our location rules (null = unknown)
  ai_title_jobs  int,             -- titles naming AI, agents, LLM, GenAI or ML (wider than our scope; context series)
  family_jobs    int,             -- titles passing the AI operations pre-filter (before Claude classification)
  complete       boolean not null default true,
  primary key (company_id, seen_at)
);
create index if not exists company_snapshots_day_idx on company_snapshots (seen_at);

-- Frozen nightly numbers. Computed from jobs + job_snapshots + company_snapshots by collector/history.py
-- and stored as they were that day, so later re-classification never rewrites published history.
-- metric e.g. open_jobs, new_jobs, closed_jobs, companies_hiring, median_pay, remote_share, tool, role, level,
-- market_total_jobs, market_us_jobs, market_ai_title_jobs; dim = '' or the tool / role / level name.
create table if not exists daily_stats (
  date       date not null,
  metric     text not null,
  dim        text not null default '',
  value      numeric,
  n          int,
  computed_at timestamptz not null default now(),
  primary key (date, metric, dim)
);

-- Public, read-only trends feed for aioperations.io/trends/ (one row, like site_feed).
create table if not exists site_stats (
  id           int primary key default 1 check (id = 1),
  generated_at timestamptz not null,
  stats        jsonb not null
);

-- Every time an employer changes the posted pay on a job (from job_versions), with the job context.
create or replace view pay_changes with (security_invoker = on) as
select v.id, v.job_id, v.changed_at, v.field, v.old_value, v.new_value,
       j.title, j.role_family, j.level, j.in_scope, j.us_eligible, c.name as company_name
from job_versions v join jobs j on j.id = v.job_id join companies c on c.id = j.company_id
where v.field in ('salary_min', 'salary_max', 'salary_period');

-- Days each job was seen open. Jobs already open on the first collection day (Dec 19 2026) are
-- "left-censored": we use the employer's publish date when the feed gives one.
create or replace view job_durations with (security_invoker = on) as
select j.id, j.company_id, j.role_family, j.level, j.in_scope, j.us_eligible, j.remote,
       coalesce(least(j.posted_at, j.first_seen), j.first_seen) as opened,
       case when j.closed_at is not null then j.last_seen end as closed,
       (coalesce(case when j.closed_at is not null then j.last_seen end, now())::date
         - coalesce(least(j.posted_at, j.first_seen), j.first_seen)::date) as days_open,
       j.closed_at is not null as is_closed,
       j.posted_at is null and j.first_seen::date = (select min(first_seen)::date from jobs) as start_unknown
from jobs j;

alter table company_snapshots enable row level security;
alter table daily_stats enable row level security;
alter table site_stats enable row level security;
do $$
begin
  if not exists (select 1 from pg_policies where tablename = 'site_stats' and policyname = 'site_stats_public_read') then
    create policy site_stats_public_read on site_stats for select to anon using (true);
  end if;
end $$;
grant select on site_stats to anon;

do $$
declare t text;
begin
  foreach t in array array['company_snapshots','daily_stats','site_stats'] loop
    execute format('drop trigger if exists %I_no_delete on %I', t, t);
    execute format('create trigger %I_no_delete before delete on %I for each statement execute function forbid_delete()', t, t);
  end loop;
end $$;
