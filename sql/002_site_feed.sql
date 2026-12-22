-- Public, read-only feed for aioperations.io (the open jobs the website shows; nothing else).
-- Written by collector/export_jobs.py after each nightly run; read by the WordPress theme with the
-- project's publishable key. Only this one table is readable by the anon role.
create table if not exists site_feed (
  id          int primary key default 1 check (id = 1),
  exported_at timestamptz not null,
  jobs_count  int not null,
  feed        jsonb not null
);
alter table site_feed enable row level security;
do $$
begin
  if not exists (select 1 from pg_policies where tablename = 'site_feed' and policyname = 'site_feed_public_read') then
    create policy site_feed_public_read on site_feed for select to anon using (true);
  end if;
end $$;
grant usage on schema public to anon;
grant select on site_feed to anon;
