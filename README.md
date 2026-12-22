# aioperations-collector

The code that builds the daily dataset behind [aioperations.io](https://aioperations.io). Each night it reads public job-board feeds (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable and Recruitee) and records every US or remote-US "AI operations" family job. The method is described at [aioperations.io/methodology](https://aioperations.io/methodology/).

This repository holds code only. The dataset lives in a private database, and no data files are kept here.

## Workflows
- `nightly.yml`: reads the boards (time budget of 30 minutes), classifies new postings, freezes the day's numbers.
- `export.yml`: refreshes the site feed after each nightly run.
- `watchdog.yml`: at 09:00 UTC, restarts the nightly run if it didn't happen.
- `archival.yml`: Sundays, backfills past postings from the Common Crawl index.
- `commoncrawl.yml` and `names.yml`: monthly board discovery and company names.
- `report.yml`: Monday dataset report. `weekly-email.yml`: Friday email.
- `backup.yml`: daily full copy of the database, restore-tested, stored in the private data repo. To get data back, see `docs/RESTORE.md`.
- `migrate.yml`: applies one SQL file by hand.
- `recheck.yml`: reads the stored postings again after a reading rule was corrected (prints every change; writes with `apply`).

## Settings
Secrets: `SUPABASE_DB_PASSWORD`, `ANTHROPIC_API_KEY` (optional: `ARCHIVE_TOKEN`, `WP_APP_PASSWORD`, `BREVO_API_KEY`, `EMAIL_TEST_TO`, `EMAIL_POSTAL_ADDRESS`).
Variables: `SUPABASE_REF`, `SUPABASE_POOLER_HOST` (optional: `ARCHIVE_REPO`, `WP_USER`).

## Forward deployed engineer pages (nearby titles)

`collector/nearby.py` records five groups of nearby job titles in their own tables (`nearby_*`, sql/017). They never enter an AI
operations number. `collector/nearby_feed.py` runs after each night and writes one public row to `nearby_feed` (sql/018), which
aioperations.io/forward-deployed-engineer/ reads. Trend lines start on the first day that covers 90% of the boards read so far,
because before that the counts rise as more boards are read, not as more jobs are posted. After a change to the counting, run the
`history` workflow: it counts every recorded day again.
