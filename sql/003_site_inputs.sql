-- What visitors give the site, written straight into the dataset (Build Plan 3a, tiers 3 and 4):
-- contact messages, weekly-email signups with their two answers, anonymous offer reports, interview questions,
-- and job-page views / apply clicks.
--
-- The website calls these functions through Supabase's REST API with the publishable (anon) key,
-- the same key it already uses to read site_feed. The anon role can only EXECUTE these four
-- functions; it still cannot read or change any table. Each function checks and trims its input.
-- Safe to run again (idempotent).

alter table subscribers   add column if not exists referrer text;
alter table subscribers   add column if not exists provider_id text;          -- id at the email provider
alter table subscribers   add column if not exists provider_synced_at timestamptz;
alter table survey_responses add column if not exists source text;           -- 'signup', 'poll:2026-12-26'
alter table offer_reports add column if not exists title text;
alter table offer_reports add column if not exists company_name text;
alter table offer_reports add column if not exists offer_month text;         -- YYYY-MM
alter table offer_reports add column if not exists accepted text;            -- yes / no / undecided
alter table offer_reports add column if not exists source_page text;
alter table offer_reports add column if not exists status text not null default 'new';   -- new / ok / rejected
alter table interview_questions add column if not exists company_name text;
alter table interview_questions add column if not exists source_page text;
alter table interview_questions add column if not exists status text not null default 'new';
alter table site_events   add column if not exists page text;

-- Messages sent through the site's contact form (employer requests are number 4 on the scoreboard).
create table if not exists inbound_messages (
  id          bigserial primary key,
  received_at timestamptz not null default now(),
  kind        text,            -- employer, press, data, job_seeker, other
  name        text,
  email       text,
  company     text,
  message     text not null,
  source_page text,
  status      text not null default 'new'    -- new, answered, spam (never deleted)
);
alter table inbound_messages enable row level security;
drop trigger if exists inbound_messages_no_delete on inbound_messages;
create trigger inbound_messages_no_delete before delete on inbound_messages for each statement execute function forbid_delete();

create or replace function aio_clip(v text, n int) returns text language sql immutable as $$
  select nullif(left(btrim(regexp_replace(coalesce(v, ''), '[\x00-\x1f]+', ' ', 'g')), n), '')
$$;

-- 1) Weekly email signup. p = {"email", "source_page", "referrer", "answers": {"current_role": ..., "target_role": ...}}
create or replace function aio_subscribe(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare
  e   text := lower(aio_clip(p->>'email', 254));
  sid bigint;
  was boolean;
  k   text;
begin
  if e is null or e !~ '^[^@\s]+@[^@\s]+\.[a-z]{2,}$' then
    return jsonb_build_object('ok', false, 'error', 'bad_email');
  end if;
  select id into sid from subscribers where email = e;
  was := sid is not null;
  if was then
    update subscribers set status = 'active' where id = sid and status = 'unsubscribed';
  else
    insert into subscribers (email, source_page, referrer)
    values (e, aio_clip(p->>'source_page', 300), aio_clip(p->>'referrer', 300))
    returning id into sid;
  end if;
  foreach k in array array['current_role', 'target_role', 'tools_known', 'salary_expectation', 'state'] loop
    if aio_clip(p->'answers'->>k, 200) is not null then
      insert into survey_responses (subscriber_id, question_key, answer, source)
      values (sid, k, aio_clip(p->'answers'->>k, 200), 'signup');
    end if;
  end loop;
  return jsonb_build_object('ok', true, 'existing', was);
end $$;

-- 2) Anonymous offer report. Email is never stored; the site sends only a hash of its domain.
create or replace function aio_report_offer(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare base numeric := nullif(regexp_replace(coalesce(p->>'base', ''), '[^0-9.]', '', 'g'), '')::numeric;
begin
  if base is null or base < 10 or base > 2000000 then
    return jsonb_build_object('ok', false, 'error', 'bad_base');
  end if;
  insert into offer_reports (role_family, level, state, remote, base, bonus, equity_flag, company_size_bucket,
                             email_domain_hash, title, company_name, offer_month, accepted, source_page)
  values (aio_clip(p->>'role_family', 40), aio_clip(p->>'level', 20), aio_clip(p->>'state', 20), aio_clip(p->>'remote', 20),
          base, nullif(regexp_replace(coalesce(p->>'bonus', ''), '[^0-9.]', '', 'g'), '')::numeric,
          case p->>'equity' when 'yes' then true when 'no' then false end,
          aio_clip(p->>'company_size', 20), aio_clip(p->>'email_domain_hash', 64), aio_clip(p->>'title', 160),
          aio_clip(p->>'company_name', 160), aio_clip(p->>'offer_month', 7), aio_clip(p->>'accepted', 12),
          aio_clip(p->>'source_page', 300));
  return jsonb_build_object('ok', true);
end $$;

-- 3) Interview question from a job seeker.
create or replace function aio_submit_question(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare q text := aio_clip(p->>'question_text', 1000);
begin
  if q is null or length(q) < 12 then
    return jsonb_build_object('ok', false, 'error', 'too_short');
  end if;
  insert into interview_questions (role_family, question_text, stage, company_name, source_page)
  values (aio_clip(p->>'role_family', 40), q, aio_clip(p->>'stage', 40), aio_clip(p->>'company_name', 160),
          aio_clip(p->>'source_page', 300));
  return jsonb_build_object('ok', true);
end $$;

-- 4) Behavior on the site: job page view, apply click, signup form shown.
create or replace function aio_log_event(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare
  ev  text := aio_clip(p->>'event', 20);
  jid bigint := case when (p->>'job_id') ~ '^[0-9]{1,12}$' then (p->>'job_id')::bigint end;
begin
  if ev not in ('view', 'apply_click', 'signup_view', 'page_view') then
    return jsonb_build_object('ok', false);
  end if;
  if jid is not null and not exists (select 1 from jobs where id = jid) then
    jid := null;
  end if;
  insert into site_events (job_id, event, referrer_type, page)
  values (jid, ev, aio_clip(p->>'referrer_type', 20), aio_clip(p->>'page', 300));
  return jsonb_build_object('ok', true);
end $$;

-- 6) Weekly-email poll answer (anonymous; one click from the email, confirmed on the site).
create or replace function aio_poll_answer(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare
  k text := aio_clip(p->>'question_key', 60);
  a text := aio_clip(p->>'answer', 200);
  d text := aio_clip(p->>'issue_date', 10);
begin
  if k is null or a is null or k !~ '^[a-z0-9_]+$' or coalesce(d, '') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' then
    return jsonb_build_object('ok', false);
  end if;
  insert into survey_responses (subscriber_id, question_key, answer, source) values (null, k, a, 'poll:' || d);
  return jsonb_build_object('ok', true);
end $$;

-- 5) Contact form.
create or replace function aio_contact(p jsonb) returns jsonb
language plpgsql security definer set search_path = public as $$
declare
  m text := aio_clip(p->>'message', 4000);
  e text := lower(aio_clip(p->>'email', 254));
begin
  if m is null or length(m) < 5 or e is null or e !~ '^[^@\s]+@[^@\s]+\.[a-z]{2,}$' then
    return jsonb_build_object('ok', false, 'error', 'missing');
  end if;
  insert into inbound_messages (kind, name, email, company, message, source_page)
  values (aio_clip(p->>'kind', 20), aio_clip(p->>'name', 120), e, aio_clip(p->>'company', 160), m, aio_clip(p->>'source_page', 300));
  return jsonb_build_object('ok', true);
end $$;

do $$
declare f text;
begin
  foreach f in array array['aio_subscribe(jsonb)', 'aio_report_offer(jsonb)', 'aio_submit_question(jsonb)', 'aio_log_event(jsonb)', 'aio_contact(jsonb)', 'aio_poll_answer(jsonb)'] loop
    execute format('revoke all on function %s from public', f);
    execute format('grant execute on function %s to anon', f);
  end loop;
end $$;
revoke all on function aio_clip(text, int) from public;
