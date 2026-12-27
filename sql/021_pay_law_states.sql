-- Virginia, Maine and Connecticut joined the pay-transparency list on Dec 27, 2026 (collector/rules.py). Stored postings in those
-- states get the same flag new ones do. Safe to run twice.
set local lock_timeout = '10s';

update jobs set pay_transparency_state = true
where state in ('VA', 'ME', 'CT') and pay_transparency_state is distinct from true;
