-- Search Console data arrives from the website instead of GitHub Actions (Dec 22, 2026).
-- Google's "email not found" bug blocks adding a service account to Search Console, but the site's
-- Site Kit plugin is already connected to the property. site/inc/gsc.php reads the numbers there every
-- day and sends them here with the publishable key plus a secret only the website holds.
-- This table keeps the SHA-256 of that secret, never the secret itself.
-- Safe to run again (idempotent).

create table if not exists ingest_keys (
  name        text primary key,
  secret_hash text not null,                 -- sha256 hex
  created_at  timestamptz not null default now()
);
alter table ingest_keys enable row level security;

-- Property totals per day. search_metrics has one row per query, and Google leaves rare queries out of
-- those rows for privacy, so summing it undercounts. Report impressions and clicks from this table.
create table if not exists search_totals (
  date        date primary key,
  impressions int not null, clicks int not null, position numeric,
  pulled_at   timestamptz not null default now()
);
alter table search_totals enable row level security;
drop trigger if exists search_totals_no_delete on search_totals;
create trigger search_totals_no_delete before delete on search_totals for each statement execute function forbid_delete();

-- p = {"secret": "...", "rows": [{"d","q","p","c","v","i","k","r","o"}], "totals": [{"d","i","k","o"}]}
create or replace function aio_search_metrics(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare n int := 0; m int := 0;
begin
  if not exists (select 1 from ingest_keys where name = 'search_console'
                 and secret_hash = encode(sha256(convert_to(coalesce(p->>'secret', ''), 'UTF8')), 'hex')) then
    return jsonb_build_object('ok', false, 'error', 'not_allowed');
  end if;

  insert into search_metrics (date, query, page, country, device, impressions, clicks, ctr, position)
  select r.d, r.q, r.p, r.c, lower(r.v), r.i, r.k, r.r, r.o
  from jsonb_to_recordset(coalesce(p->'rows', '[]')) as r(d date, q text, p text, c text, v text, i int, k int, r numeric, o numeric)
  on conflict (date, query, page, country, device) do update set
    impressions = excluded.impressions, clicks = excluded.clicks, ctr = excluded.ctr,
    position = excluded.position, pulled_at = now();
  get diagnostics n = row_count;

  insert into search_totals (date, impressions, clicks, position)
  select t.d, t.i, t.k, t.o
  from jsonb_to_recordset(coalesce(p->'totals', '[]')) as t(d date, i int, k int, o numeric)
  on conflict (date) do update set
    impressions = excluded.impressions, clicks = excluded.clicks, position = excluded.position, pulled_at = now();
  get diagnostics m = row_count;

  return jsonb_build_object('ok', true, 'rows', n, 'totals', m);
end $$;

revoke all on function aio_search_metrics(jsonb) from public;
grant execute on function aio_search_metrics(jsonb) to anon;
