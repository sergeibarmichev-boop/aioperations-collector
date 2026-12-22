-- Undo the early closes of Dec 20 2026.
-- Bug: the collector added one miss per successful run, and Dec 20 had three runs (00:24, a cancelled
-- 02:48 run, 04:09), so jobs last seen Dec 19 reached 3 misses in one day and 120 were closed.
-- Fixed in collector/run.py (misses now count distinct days). No job could truly reach 3 missed days
-- by Dec 20, so every job closed on Dec 20 is reopened. An audit row goes to job_versions
-- (field 'closed_at_undo'); reopened_count is not touched because these jobs never really closed.
begin;
insert into job_versions (job_id, field, old_value, new_value)
select id, 'closed_at_undo', closed_at::text, null
from jobs where closed_at::date = date '2026-12-20';

update jobs j set closed_at = null,
       missed_runs = (select count(distinct s.seen_at) from company_snapshots s
                      where s.company_id = j.company_id and s.seen_at > j.last_seen::date)
where closed_at::date = date '2026-12-20';
commit;
