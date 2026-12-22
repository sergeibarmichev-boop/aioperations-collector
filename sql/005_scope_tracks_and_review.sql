-- 005: two tracks (operations / engineering), a confidence bar for the site, and the first human scope review.
-- Scope decision Dec 19, 2026 (see collector/scope.py). Nothing is deleted: reviews are rows, jobs keep history.

-- 1. New role family for the engineering track.
alter table jobs drop constraint if exists jobs_role_family_check;
alter table jobs add constraint jobs_role_family_check check (role_family in
  ('specialist','analyst','engineer','manager','lead','associate','head','agent_operator','automation_specialist',
   'agentic_engineer','other'));

-- 2. Human scope reviews: kept forever, one row per decision. Applying a review updates the job and sets
--    confidence = 1 (a person looked), so the site's confidence bar never hides a reviewed job.
create table if not exists scope_reviews (
  id            bigserial primary key,
  job_id        bigint not null references jobs(id),
  reviewed_at   timestamptz not null default now(),
  reviewer      text not null,
  decision      text not null check (decision in ('keep','move_track','exclude')),
  role_family   text,                 -- new family when decision = move_track or keep
  note          text
);
create index if not exists scope_reviews_job_idx on scope_reviews (job_id);
alter table scope_reviews enable row level security;

-- 3. The review of the 123 jobs open on Dec 19, 2026 (reviewer: Claude for Sergei Barmichev, by title and posting text).
insert into scope_reviews (job_id, reviewer, decision, role_family, note) values
  -- excluded: not AI operations and not agent engineering
  (335, 'claude/sergei 2026-12-19', 'exclude', null, 'security engineer'),
  (16,  'claude/sergei 2026-12-19', 'exclude', null, 'product engineering (analytics), not agent building or operating'),
  (449, 'claude/sergei 2026-12-19', 'exclude', null, 'drug-discovery software engineer'),
  (270, 'claude/sergei 2026-12-19', 'exclude', null, 'trading-systems developer'),
  (528, 'claude/sergei 2026-12-19', 'exclude', null, 'trading-systems developer'),
  (119, 'claude/sergei 2026-12-19', 'exclude', null, 'product manager'),
  (343, 'claude/sergei 2026-12-19', 'exclude', null, 'product manager'),
  (43,  'claude/sergei 2026-12-19', 'exclude', null, 'learning/content designer'),
  (44,  'claude/sergei 2026-12-19', 'exclude', null, 'learning/content designer'),
  (323, 'claude/sergei 2026-12-19', 'exclude', null, 'insurance agent (the word agent means a person)'),
  (326, 'claude/sergei 2026-12-19', 'exclude', null, 'pre-sales solutions internship'),
  (482, 'claude/sergei 2026-12-19', 'exclude', null, 'HR operations internship, AI incidental'),
  (487, 'claude/sergei 2026-12-19', 'exclude', null, 'AIOps at an IT-monitoring vendor'),
  -- moved to the engineering track: builders of agents / agentic systems
  (478, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'AI Agent Engineer'),
  (252, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'AI Agent Engineer'),
  (64,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'client-facing agent engineer (vendor)'),
  (367, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'Agentic AI Engineer'),
  (345, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'forward deployed agentic engineer'),
  (373, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'agent development engineer'),
  (65,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'forward deployed engineer'),
  (13,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'forward deployed engineer'),
  (233, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'forward deployed engineer'),
  (247, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'member of technical staff, agentic'),
  (468, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'AI engineer, agentic systems'),
  (476, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'staff AI engineer, agentic systems'),
  (366, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'agentic engineer'),
  (189, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'solutions architect, agentic automation'),
  (123, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'infrastructure engineer, agentic platform'),
  (489, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'software engineer, agentic architecture'),
  (341, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'software engineer, AI automation'),
  (342, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'software engineer, IT AI automation'),
  (99,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'software engineer, agentic engineering'),
  (254, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'software engineer, internal tools & AI automation'),
  (31,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'staff software engineer, agentic applications'),
  (34,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'staff fullstack engineer, agentic applications'),
  (521, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'staff software engineer, agentic applications'),
  (132, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'director of engineering, agentic engineering'),
  (217, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'head of agentic field engineering'),
  (294, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'staff technical lead, agentic dev'),
  (537, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'conversation & agentic experience architect'),
  (203, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'software engineer, AI automation'),
  (84,  'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'model operations lead for an AI gateway product (ML serving)'),
  (125, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'ML infrastructure titled AI Operations at an AI product company'),
  (126, 'claude/sergei 2026-12-19', 'move_track', 'agentic_engineer', 'ML infrastructure titled AI Operations at an AI product company'),
  -- kept on the operations track after a second look (noted because they were borderline)
  (500, 'claude/sergei 2026-12-19', 'keep', 'engineer', 'operations engineer applying AI to regulatory ops'),
  (499, 'claude/sergei 2026-12-19', 'keep', 'engineer', 'operations engineer applying AI to regulatory ops'),
  (359, 'claude/sergei 2026-12-19', 'keep', 'automation_specialist', 'leads deployment and operation of the automation program'),
  (412, 'claude/sergei 2026-12-19', 'keep', 'automation_specialist', 'builds automations inside revenue operations'),
  (124, 'claude/sergei 2026-12-19', 'keep', 'manager', 'internal agentic transformation program'),
  (546, 'claude/sergei 2026-12-19', 'keep', 'manager', 'sales AI strategy and operations'),
  (285, 'claude/sergei 2026-12-19', 'keep', 'specialist', 'agentic solutions inside benefits operations; watch for pre-sales'),
  (320, 'claude/sergei 2026-12-19', 'keep', 'analyst', 'board is a VC (Pear VC); employer is the portfolio company Gryps — company attribution to fix');

-- 4. Apply the reviews to the jobs (idempotent).
update jobs j set in_scope = false, confidence = 1,
       scope_reason = 'human review 2026-12-19: ' || r.note
from scope_reviews r where r.job_id = j.id and r.decision = 'exclude' and r.reviewer = 'claude/sergei 2026-12-19';

update jobs j set role_family = r.role_family, confidence = 1,
       scope_reason = 'human review 2026-12-19: engineering track — ' || r.note
from scope_reviews r where r.job_id = j.id and r.decision = 'move_track' and r.reviewer = 'claude/sergei 2026-12-19';

update jobs j set confidence = 1, role_family = coalesce(r.role_family, j.role_family)
from scope_reviews r where r.job_id = j.id and r.decision = 'keep' and r.reviewer = 'claude/sergei 2026-12-19';

-- 5. The handy view follows the same definition as collector/scope.py (operations track, confidence bar).
create or replace view open_jobs with (security_invoker = on) as
select j.*, c.name as company_name, c.domain as company_domain,
       (current_date - j.first_seen::date) as days_open
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null and j.in_scope is true and j.us_eligible is not false
  and coalesce(j.confidence, 1) >= 0.8 and coalesce(j.role_family, 'other') <> 'agentic_engineer';

create or replace view open_jobs_engineering with (security_invoker = on) as
select j.*, c.name as company_name, c.domain as company_domain,
       (current_date - j.first_seen::date) as days_open
from jobs j join companies c on c.id = j.company_id
where j.closed_at is null and j.in_scope is true and j.us_eligible is not false
  and coalesce(j.confidence, 1) >= 0.8 and j.role_family = 'agentic_engineer';
