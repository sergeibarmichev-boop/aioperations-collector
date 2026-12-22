-- Dec 20 2026 work order, section A: faster nightly + watchdog.
-- 1) ETag of each board's last successful read (one-request feeds). The nightly sends it as
--    If-None-Match; a 304 means the board is unchanged and counts as a successful read.
-- Needs a moment with no collector running (ALTER waits for the nightly's row locks); fail fast instead of queueing.
set lock_timeout = '5s';
alter table companies add column if not exists feed_etag text;

-- 2) Pipeline events: what the watchdog saw and did (missed nightly, re-run started, still missing).
--    Read by collector/report.py for the weekly report. Never deleted.
create table if not exists pipeline_events (
  id      bigserial primary key,
  at      timestamptz not null default now(),
  kind    text not null,          -- nightly_missing, nightly_rerun_started, nightly_still_missing, history_rerun_started
  day     date,                   -- the collection day concerned (UTC)
  detail  jsonb
);
alter table pipeline_events enable row level security;   -- no anon access (RLS on, no policies)

drop trigger if exists pipeline_events_no_delete on pipeline_events;
create trigger pipeline_events_no_delete before delete on pipeline_events
  for each statement execute function forbid_delete();
