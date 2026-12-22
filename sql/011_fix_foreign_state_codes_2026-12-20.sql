-- Jobs marked US because a foreign region code looked like a US state (Utrecht NL-UT -> UT,
-- Comunidad de Madrid ES-MD -> MD). Rule fixed in collector/rules.py; this corrects rows already stored.
-- Audit rows go to job_versions. Nothing is deleted.
begin;
create temp table fix_ids on commit drop as
select id from jobs
where us_eligible is true
  and (id in (583, 625)
       or (location_raw ~* '\m(utrecht|rotterdam|madrid|barcelona|portugal|lisbon|italy|milan|sweden|stockholm|switzerland|zurich|denmark|copenhagen|belgium|brussels|netherlands|spain)\M'
           and location_raw !~* '(united states|usa|\mus\M)'
           and location_raw !~ ',\s*[A-Z]{2}\s*$'));

insert into job_versions (job_id, field, old_value, new_value)
select id, 'us_eligible', 'true', 'false' from fix_ids;

update jobs set us_eligible = false, state = null where id in (select id from fix_ids);
commit;
