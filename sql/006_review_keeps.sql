-- 006: the rest of the Dec 19 review. The work order (Dec 19, 2026) reviewed all 123 open jobs: 13 excluded,
-- 31 moved to engineering, 8 borderline kept; the other 71 were kept as they were. 30 of those 71 have a
-- classifier confidence below the site's 0.8 bar, so 005 alone hid them. They are recorded here as 'keep'
-- (classifier confidence left as it was) and the scope rule counts a reviewed keep as passing the bar.
insert into scope_reviews (job_id, reviewer, decision, role_family, note)
select id, 'claude/sergei 2026-12-19', 'keep', null,
       'kept in the Dec 19 review of the 123 open jobs; classifier confidence below 0.8'
from jobs
where id in (
  6, 7, 38, 40, 45, 46, 47, 72, 73, 74, 91, 100, 102, 134, 153, 156, 171, 185, 232, 315, 364, 365, 376, 388, 394, 415, 491, 492, 494, 498
) and not exists (select 1 from scope_reviews r where r.job_id = jobs.id);

create or replace view open_jobs with (security_invoker = on) as
select j.*, c.name as company_name, c.domain as company_domain,
       (current_date - j.first_seen::date) as days_open
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null and j.in_scope is true and j.us_eligible is not false
  and (coalesce(j.confidence, 1) >= 0.8
       or exists (select 1 from scope_reviews r where r.job_id = j.id and r.decision in ('keep', 'move_track')))
  and coalesce(j.role_family, 'other') <> 'agentic_engineer';

create or replace view open_jobs_engineering with (security_invoker = on) as
select j.*, c.name as company_name, c.domain as company_domain,
       (current_date - j.first_seen::date) as days_open
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null and j.in_scope is true and j.us_eligible is not false
  and (coalesce(j.confidence, 1) >= 0.8
       or exists (select 1 from scope_reviews r where r.job_id = j.id and r.decision in ('keep', 'move_track')))
  and j.role_family = 'agentic_engineer';
