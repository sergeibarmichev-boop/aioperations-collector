-- Corrections from the Dec 22, 2026 check of every listed job against its original posting. Safe to run twice.
-- Nothing is deleted: duplicate boards are switched off and point at the board that stays.
-- Then run the "recheck" workflow (collector/recheck.py) and recount Dec 20 and Dec 22 (history workflow).
set local lock_timeout = '10s';

alter table companies add column if not exists duplicate_of bigint references companies(id);
comment on column companies.duplicate_of is
  'Same board as this company id, tracked a second time under other letter case. Never read or counted.';

-- 1. One board tracked twice ("...|Careers" and "...|careers"). Keep the one that has been read, then the older one.
with ranked as (
  select id, first_value(id) over (partition by ats_type, lower(ats_slug)
                                   order by (last_fetch_ok is not null) desc, id) as keep
  from companies where duplicate_of is null
)
update companies c set duplicate_of = r.keep, active = false
from ranked r where r.id = c.id and r.keep <> r.id;

update companies set active = true
where not active and duplicate_of is null and id in (select duplicate_of from companies);

-- 2. The same posting recorded once under each board: the copy leaves the dataset, the row stays for the record.
update jobs j set in_scope = false, scope_reason = 'Duplicate of job ' || o.id || ': one board was tracked twice.'
from companies c, jobs o
where c.id = j.company_id and c.duplicate_of is not null
  and o.company_id = c.duplicate_of and lower(o.ats_job_id) = lower(j.ats_job_id)
  and j.in_scope;

-- 3. Company names. The legal-entity number in front ("9107 Verizon Corp Rsrcs Group") is not part of the name.
update companies set name = regexp_replace(name, '^\s*\d[\d-]*\s+(-\s+)?', '')
where ats_type = 'workday' and name ~ '^\s*\d[\d-]*\s+\S' and ats_slug !~ '^\d';

update companies set name = 'Verizon' where ats_type = 'workday' and ats_slug ilike 'verizon|%';
update companies set name = 'Capital One' where ats_type = 'workday' and ats_slug ilike 'capitalone|%';
update companies set name = 'Rapid7' where ats_type = 'workday' and ats_slug ilike 'mymoose|%';      -- named in the posting
update companies set name = 'Dataminr' where name = 'Dataminr UK';
update companies set name = 'Mesh' where name = 'mesh';

-- 4. "Salesforce Ventures" is an investor in the text of three Writer jobs, not a tool the job uses.
update jobs set tools = array_remove(tools, 'Salesforce')
where 'Salesforce' = any(tools) and description_raw ~* 'salesforce ventures'
  and regexp_replace(description_raw, 'salesforce ventures', '', 'gi') !~* '\msalesforce\M';

-- 5. Nearby titles (forward deployed engineer and others): the copies on duplicate boards leave the counts.
-- ('adjacent' = recorded, not counted.)
update nearby_jobs n set fit = 'adjacent'
from companies c where c.id = n.company_id and c.duplicate_of is not null and n.fit <> 'adjacent';
