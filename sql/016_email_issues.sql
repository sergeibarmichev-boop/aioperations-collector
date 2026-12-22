-- One row per weekly email issue: what was built, tested, approved and sent (Dec 22, 2026).
-- The unique issue_date plus the status is what stops an issue from going out twice.
-- Safe to run again (idempotent).
create table if not exists email_issues (
  issue_date  date primary key,
  subject     text not null,
  html        text not null,
  meta        jsonb,
  campaign_id bigint,                                   -- id at Brevo
  status      text not null default 'draft',            -- draft, sending, sent
  recipients  int,
  stats       jsonb,                                    -- Brevo's delivered/opened/clicked counts
  created_at  timestamptz not null default now(),
  tested_at   timestamptz, sent_at timestamptz, stats_at timestamptz
);
alter table email_issues enable row level security;
drop trigger if exists email_issues_no_delete on email_issues;
create trigger email_issues_no_delete before delete on email_issues for each statement execute function forbid_delete();
