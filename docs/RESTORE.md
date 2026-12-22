# Getting the database back from a copy

Copies are in the private repo `aioperations-data`, under Releases named `db-YYYY-MM`. There is one per day: a `.dump` file (the whole database) and a `.json` file (row count and content hash of every table).

1. Download the `.dump` file for the day you want.
2. Make a new, empty Supabase project. Never restore over the old one; the command refuses a database that already has tables.
3. With Postgres 17 tools and Python installed, run this from this repo, using the new project's session-pooler connection string:

   ```
   pip install -r requirements.txt
   RESTORE_DSN='postgresql://...' python -m collector.backup restore FILE.dump
   ```

4. Point things at the new project: the `SUPABASE_REF` and `SUPABASE_POOLER_HOST` variables and the `SUPABASE_DB_PASSWORD` secret in this repo, and the Supabase address and key in the website theme.

The daily job runs the same restore into a plain Postgres 17 and stores a copy only if every table matches. A restore into a real Supabase project has not been rehearsed.

Not in the copy: anything outside the `public` schema (only Supabase's own bookkeeping as of Dec 22, 2026), project settings, passwords and keys.
