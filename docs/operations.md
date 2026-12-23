# Running EduSmart AI for real schools

## Before going live

1. Set these for the API: `EDUSMART_ENVIRONMENT=production`, the database URL of the `edusmart_app` role, new secrets (not those from development), `EDUSMART_APP_URL` with https, the mail server, `EDUSMART_ALERT_EMAIL` and `EDUSMART_ANTHROPIC_API_KEY`. The API does not start without the mail server, the alert email and https.
2. Do not give the API `EDUSMART_MIGRATION_DATABASE_URL`. That role can do everything. Only migrations, `app.cli` and backups need it.
3. If the database is on another machine, end both database URLs with `?ssl=require`.
4. Set `EDUSMART_TRUSTED_PROXIES` to the number of proxies between visitors and the API, usually 1 or 2. Check it: sign in, then look at the address of that sign-in in the activity log. It must be your own public address. If the number is too low, the log and the sign-in limit see the proxy instead of the visitor. If it is too high, visitors can make up their address.
5. Have the host of the frontend send these headers with its pages. The page brings its own content policy, but these work only as headers:

   ```
   Strict-Transport-Security: max-age=31536000
   X-Content-Type-Options: nosniff
   X-Frame-Options: DENY
   ```

6. Set up the daily backup, the monthly restore test and the uptime service below. Then open System as the platform admin and check that nothing is overdue.
7. Keep `EDUSMART_ENCRYPTION_KEY` and `EDUSMART_BACKUP_KEY` in a password manager, away from the server and the backups. Without the first, every admin has to set up their second step again. Without the second, no backup can be read.

## Backups

`python -m app.cli backup` writes one encrypted file with everything in the database, attachments included, and deletes files older than `EDUSMART_BACKUP_KEEP_DAYS` (35). The newest 7 are always kept.

The machine that runs it needs:

- `pg_dump` and `pg_restore` of the same PostgreSQL version as the database, for example 16. The commands refuse others, because a backup made with a newer version can fail to restore.
- The same settings as the API, plus `EDUSMART_MIGRATION_DATABASE_URL`, `EDUSMART_BACKUP_DIR` and `EDUSMART_BACKUP_KEY`.
- Storage that is not lost with the database. Copy the folder to another provider or account as well.

The user in the owner URL must be the owner of the tables, and must be allowed to create databases for the restore test.

With cron, at 01:30 every day and at 03:00 on the first of each month:

```
30 1 * * * cd /srv/edusmart/backend && .venv/bin/python -m app.cli backup
0 3 1 * * cd /srv/edusmart/backend && .venv/bin/python -m app.cli test-restore
```

`test-restore` puts the newest backup into a new database, compares the number of rows in every table with what was saved, checks that schools are still kept apart, notes how long it took, and deletes the copy. With `EDUSMART_RESTORE_DATABASE_URL` it uses that server instead of the live one.

If either command fails, it emails `EDUSMART_ALERT_EMAIL`. If it does not run at all, the API sends an email after 26 hours without a backup, or 32 days without a restore test.

A daily backup means that up to a day of work can be lost. If your database host offers point-in-time recovery, turn it on too.

## Restoring for real

1. Stop the API, so that nobody adds to the damaged database. Keep that database until you are done.
2. Create an empty database and put its owner URL in `EDUSMART_RESTORE_DATABASE_URL`.
3. Run `python -m app.cli restore`, or add the path of an older backup. It refuses a database that is not empty, and saves nothing if anything goes wrong.
4. On a new server, let the app's role sign in. In `psql`, run `ALTER ROLE edusmart_app LOGIN;` and then `\password edusmart_app`.
5. Point `EDUSMART_DATABASE_URL` and `EDUSMART_MIGRATION_DATABASE_URL` at the new database. Keep the same `EDUSMART_ENCRYPTION_KEY`.
6. Run `alembic upgrade head`, start the API, and open System and one school.
7. Tell the schools which day's data they have. Emails that were waiting when the backup was made can go out a second time.

## Alerts

The API emails `EDUSMART_ALERT_EMAIL` about:

| What | When | Then quiet for |
| --- | --- | --- |
| Errors in the app | 5 in 10 minutes | 1 hour |
| Background work that failed | at once | 1 hour |
| Emails that could not be sent after all tries | at once | 1 day |
| AI service not answering | 5 times in an hour | 6 hours |
| Backup or restore test overdue | after 26 hours or 32 days, in production only | 1 day |

An app that is down, or whose mail server is down, cannot email anyone. So have an uptime service open `https://YOUR-ADDRESS/api/v1/health` every few minutes and tell you when the answer is not 200. It answers 503 if the database, the background work or the mail server does not work, and says which.

Let the hosting itself check `/health` instead. That one only says that the process answers, because a restart does not repair a mail server.

Each API process counts for itself, and a restart starts the count again.

## Every month

- Look at System: backups, the restore test and how long it took.
- Run `pip-audit -r requirements.txt` in `backend` (install it with `pip install pip-audit`) and `npm audit` in `frontend`, and update what they report.
