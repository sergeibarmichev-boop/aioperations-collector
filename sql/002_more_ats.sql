-- Dec 19 2026: allow Workday boards (slug = tenant|wdN|site).
alter table companies drop constraint if exists companies_ats_type_check;
alter table companies add constraint companies_ats_type_check check (ats_type in
  ('greenhouse','lever','ashby','workable','smartrecruiters','recruitee','workday','personio','bamboohr','jazzhr','other'));
