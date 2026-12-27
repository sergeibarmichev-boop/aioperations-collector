-- One role posted in two cities (Fictiv "AI Ops Engineer", jobs 368 and 369, both open since Dec 19, 2026) had two role keys,
-- "ai ops engineer" and "ai operations engineer", and was counted as two on every recorded day. The key is corrected in
-- collector/scope.py; this lowers the days already recorded. A full recount is not used, because it would also move Dec 22 for an
-- unrelated job. Safe to run twice: a day counted or corrected after the cut-off is left alone. Then run the history workflow.
set local lock_timeout = '10s';

update daily_stats set value = value - 1, computed_at = now()
where metric = 'open_roles' and dim = '' and value is not null
  and date between '2026-12-19' and '2026-12-27'
  and computed_at < '2026-12-27 12:00+00';
