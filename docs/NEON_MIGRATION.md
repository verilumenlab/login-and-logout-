# Moving the WorkPulse database from Render to Neon

Render's free Postgres is deleted 30 days after it is created. Neon's free Postgres does not expire.
The backend already supports Neon connection strings, so the move is: create the Neon database, copy the
data across once, then point Render at Neon.

Plan about 15 minutes. Do it outside working hours: anything saved between the copy (step 3) and the
switch (step 4) stays in the old database.

## 1. Create the Neon project

1. Sign in at https://console.neon.tech and create a project.
2. **Region:** AWS Asia Pacific (Singapore), `ap-southeast-1`, the same region as the Render service.
3. **Postgres version:** the same as the Render database or newer (Render shows it on the database page).
4. On the project dashboard, click **Connect** and turn **Connection pooling off**. Copy that
   connection string. It is the **direct** one: its host has no `-pooler`, for example
   `postgresql://neondb_owner:...@ep-xxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require`

The backend keeps its own connection pool, so use the direct string everywhere, including for the
copy and for migrations.

## 2. Get the old database's address

Render dashboard → **workpulse-db** → **Connect** → copy the **External Database URL**.

## 3. Copy the data

You need the PostgreSQL command-line tools (`pg_dump`, `pg_restore`), at least as new as the newer of the
two databases. On Windows, install PostgreSQL from https://www.postgresql.org/download/windows/ and pick
only "Command Line Tools".

```bash
# Replace the two values with the URLs from steps 1 and 2.
RENDER_URL='postgresql://workpulse:...@dpg-xxx.singapore-postgres.render.com/workpulse'
NEON_URL='postgresql://neondb_owner:...@ep-xxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require'

pg_dump  --format=custom --no-owner --no-acl --dbname="$RENDER_URL" --file=workpulse.dump
pg_restore --no-owner --no-acl --dbname="$NEON_URL" workpulse.dump
```

Restore into the new, empty Neon database. Do not start the app against Neon before this step: the
copy includes the migration history, and Render applies the newer migrations (0016, 0017) itself in step 4.

Quick check that the data arrived (the counts should match the old database):

```bash
psql "$NEON_URL" -c "select count(*) from users; select count(*) from attendance_days;"
```

## 4. Switch Render to Neon

1. Render dashboard → **workpulse-api** → **Environment** → set `DATABASE_URL` to the Neon direct
   connection string from step 1. Paste it as-is.
2. Save. Render redeploys; on start it runs `alembic upgrade head` against Neon.
3. Sign in to the web portal and check the employee list and today's attendance.

## 5. Clean up (after a few days of normal use)

- Delete the `databases:` block at the end of `render.yaml`, and delete **workpulse-db** in the Render dashboard.
- Delete `workpulse.dump`: it contains every employee's data.

## Good to know

- **Scale to zero:** on the free plan Neon pauses the database after 5 idle minutes. The first request
  afterwards takes a moment longer while it wakes up. Nothing is lost.
- **Free plan limits:** 0.5 GB of storage, plus a monthly compute allowance. Report workbooks are now
  stored in the database. Their contents are cleared automatically 90 days after creation (the report
  row stays, and an old report is rebuilt if someone downloads it), so storage stays small.
- **Backups:** Neon can restore the database to any moment within your plan's restore window
  (short on the free plan). Console → **Backup & Restore**.
