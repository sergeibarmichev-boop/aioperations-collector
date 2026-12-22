-- 018: the forward deployed engineer pages on aioperations.io (Dec 22 2026). Needs 017.
-- nearby_feed: one public row per group, read by the website with the publishable key. Separate from site_feed and
-- site_stats on purpose: nothing in it can reach an AI operations number. Written by collector/nearby_feed.py.
-- nearby_boards.first_read: a job on a board read for the first time was not posted that day, so it is not "new".
-- Safe to run twice.
set lock_timeout = '5s';

alter table nearby_boards add column if not exists first_read date;
update nearby_boards set first_read = read_at::date where first_read is null;
alter table nearby_boards alter column first_read set default current_date;

create table if not exists nearby_feed (
  group_key    text primary key,
  generated_at timestamptz not null,
  feed         jsonb not null
);
alter table nearby_feed enable row level security;
do $$
begin
  if not exists (select 1 from pg_policies where tablename = 'nearby_feed' and policyname = 'nearby_feed_public_read') then
    create policy nearby_feed_public_read on nearby_feed for select to anon using (true);
  end if;
end $$;
grant select on nearby_feed to anon;

-- "Washington, D.C." had been read as the state of Washington (fixed in rules.py the same day).
update nearby_jobs set state = 'DC', city = 'Washington' where state = 'WA' and location_raw ~* '\mwashington,?\s*d\.?\s?c\M';
