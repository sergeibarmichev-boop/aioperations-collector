-- 007: company attribution for VC / accelerator boards (work order Dec 19, 2026, item 9).
-- A board that lists portfolio companies' jobs (Pear VC, YC, a16z ...) is the *source board*; the employer is
-- taken from the posting (jobs.employer_name, filled by the classifier from v2.1 on). Nothing is overwritten:
-- company_id keeps pointing at the board.
alter table jobs add column if not exists employer_name text;
alter table companies add column if not exists is_aggregator boolean not null default false;

-- Job 320 (Dec 19 review): board Pear VC, employer Gryps.
update jobs set employer_name = 'Gryps' where id = 320 and employer_name is null;
update companies set is_aggregator = true where id = (select company_id from jobs where id = 320);
-- Only boards confirmed by a person are flagged (a name rule would catch employers such as Capital One).
-- First run of this file (Dec 19) used a name rule; this resets anything it flagged except Pear VC.
update companies set is_aggregator = false
where is_aggregator and id <> (select company_id from jobs where id = 320);
