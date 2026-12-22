-- Dec 20 2026 work order, C9: vendor vs adopter, industry, size, public/private for every employer
-- with an in-scope job. Each classification is a new row (never updated or deleted); the view shows
-- the latest per employer. employer_name is '' for the board's own company, or the hiring company
-- named in the posting when the board is a VC / accelerator board (jobs.employer_name, sql/007).
set lock_timeout = '5s';
create table if not exists company_profiles (
  id             bigserial primary key,
  company_id     bigint not null references companies(id),
  employer_name  text not null default '',
  company_kind   text not null check (company_kind in ('ai_vendor', 'adopter', 'ai_services', 'staffing', 'unknown')),
  sells_agents   boolean,        -- the company's own product is AI agents / agent platform
  industry_code  text,           -- NAICS 2017 sector, 2 digits (e.g. 52 finance and insurance)
  industry_label text,
  industry_detail text,          -- free text, e.g. "regional bank", "hospital system"
  size_bucket    text check (size_bucket in ('1-10', '11-50', '51-200', '201-1000', '1001-5000', '5000+')),
  size_source    text,           -- posting | model_knowledge | null
  is_public      boolean,        -- listed on a stock exchange; null when not known
  confidence     numeric,
  reason         text,
  model          text not null,
  version        text not null,
  cost_usd       numeric,        -- counts toward the classifier's monthly cap
  classified_at  timestamptz not null default now()
);
create index if not exists company_profiles_company on company_profiles (company_id, employer_name, classified_at desc);
alter table company_profiles enable row level security;

create or replace view company_profile_current as
select distinct on (company_id, employer_name) *
from company_profiles
order by company_id, employer_name, classified_at desc;

drop trigger if exists company_profiles_no_delete on company_profiles;
create trigger company_profiles_no_delete before delete on company_profiles
  for each statement execute function forbid_delete();
