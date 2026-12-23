# EduSmartAi

School management with AI help for teachers. One FastAPI application, a React frontend and a PostgreSQL database shared by many schools.

## Run it locally

You need Python 3.13, Node 22 and PostgreSQL 16.

1. Create an empty database, then copy `backend/.env.example` to `backend/.env` and fill it in.
2. Set up the backend:

   ```sh
   cd backend
   python -m venv .venv && . .venv/bin/activate
   pip install -r requirements-dev.txt
   alembic upgrade head
   ```

3. The migration creates the `edusmart_app` database role without a login. In `psql`, as the database owner, run `ALTER ROLE edusmart_app LOGIN;` and then `\password edusmart_app`. Put that password in `EDUSMART_DATABASE_URL`.
4. Create the first platform admin. This prints a link for choosing a password:

   ```sh
   python -m app.cli create-platform-admin you@example.com
   ```

5. Start the API with `uvicorn app.main:app --reload`.
6. In another terminal, start the frontend and open http://localhost:5173:

   ```sh
   cd frontend
   npm ci
   npm run dev
   ```

Without a mail server, the API prints each email, including its link, in its log.

## Reset a lost second step

If an admin loses both their authenticator app and their recovery codes, first make sure it is really them. Then run this on the server:

```sh
python -m app.cli reset-second-step admin@example.com
```

It signs them out everywhere. They still need their password, and set up a new authenticator at the next sign-in. The school's activity log records it.

## Test it

The tests need the owner URL of an empty, disposable database. They set the password of its server's `edusmart_app` role. The backup tests also need `pg_dump` and `pg_restore` of the server's version.

```sh
cd backend
EDUSMART_TEST_OWNER_URL=postgresql+asyncpg://OWNER:PASSWORD@localhost:5432/edusmart_test pytest
```

## How schools are kept apart

- Each request reads the user's role from the database, then sets the school for that one transaction (`app/deps.py`).
- PostgreSQL row-level security refuses other schools' rows, even if a query forgets its filter.
- The API will not start with a database role that bypasses these rules.
- A new table needs its policies in the migration and an entry in `tests/test_schools.py`. A test fails until it has one.

## Who can see students

- Admins change student records. Accountants read them. Platform admins cannot open them.
- Teachers see the students of the sections they are assigned to in the current year.
- Parents see the attendance, dues and receipts of the children whose guardian record is linked to their account (`guardians.membership_id`). Staff can be parents too.
- The activity log names students by admission number only, because its entries cannot be erased.

## Attendance rules

- There is one record per student per day. The database enforces it.
- Teachers mark and correct their assigned sections on the same day, by the school's timezone. After that, only an admin can, with a reason. Every change is in the activity log.
- Percentage is present plus late days, divided by marked days. Holidays and unmarked days are left out, including days that became a holiday after they were marked.

## Fee rules

- Accountants set fees, create dues, record payments and reverse them. Admins can too, and only admins give or withdraw concessions.
- A fee structure with dues is never changed. Saving it again makes a new version for later dues.
- A student gets each instalment number once a year, even after the structure is replaced or the student changes class. The database enforces it.
- Amounts are exact decimals (`numeric(12, 2)`), sent to the browser as text.
- What is left to pay is always worked out from the due, its concessions and its payments (`app/fees.py`). It is not stored.
- The web app's database role can only add dues and payments, not change or delete them. A reversal is a new payment row with a negative amount.
- Receipts are numbered per school and academic year. The number is taken in the same transaction as the payment, so there are no gaps.
- Payments fill the oldest due date first, and cannot be more than what is left to pay.
- Receipts are drawn with the Noto fonts in `backend/app/fonts` (SIL Open Font License), which cover English and nine Indian scripts.

## Notices and alerts

- A notice goes to the whole school (all staff, and parents of this year's students), or to one class or section (its parents and assigned teachers). Each person gets it once. It cannot be changed or taken back after it goes out.
- Parents hear of an absence on the same day, 15 minutes after the attendance was saved, so a teacher can correct a mistake first. An alert still waiting is cancelled if the mark is corrected.
- Parents get one reminder before a fee is due and one after it is overdue. The school sets how many days before. A paid fee is not reminded.
- Every message shows in the app. A person can turn email off, and important notices are emailed anyway.
- `app/worker.py` does this work inside the API process, about every 20 seconds. The queue is the `notifications` table, so nothing is lost in a restart. A failed email is tried 3 more times, after 1, 5 and 30 minutes. Several API processes can run at once.
- If the server stops right after an email is handed over, before that is saved, the email can go out twice.
- Attachments are stored in the database: PDF, JPEG or PNG, up to 3 files of 5 MB each. Emails link to the app instead of carrying them.

## AI question papers

- A teacher chooses one of their own classes and subjects, topics, marks, question types and an easy/medium/hard mix, and can paste notes. AI writes a draft with an answer key. The teacher edits it, can replace single questions, and approves it. PDFs say DRAFT until then.
- Development uses NVIDIA's free service and production uses Claude. Set `EDUSMART_NVIDIA_API_KEY` or `EDUSMART_ANTHROPIC_API_KEY` in `backend/.env`. NVIDIA's free service is for trials and may keep what it is sent, so production refuses to start with it. The models are settings too, see `.env.example`.
- `app/ai.py` is the only file that talks to an AI service. With Claude, a request that the model declines by mistake is answered by another Claude model, at that model's price. Claude Opus 5.6 needs an Anthropic account with 30-day data retention.
- A draft must match the question types, counts and difficulty that were asked for. One that does not is refused and written once more. After a second one, the teacher sees the reasons. The app cannot check that an answer is right, so the teacher must.
- Requests wait in the `ai_jobs` table. If the service does not answer, a request is tried again after 1, 2, 5, 10 and 30 minutes, then hourly for about a day. The teacher can try at once or stop it.
- Each school has a monthly limit in US dollars, 5 unless the platform admin changes it. Zero turns AI off. Past the limit new requests are refused, but requests already being written are finished, so a school can go over by the cost of those (at most 5 for each API process). Refused drafts count, because they are paid for. NVIDIA's service is free and counts as zero.
- Only the board, class, subject and what the teacher typed are sent. Text with the full name of one of the school's students is refused. A first name alone or other details in the notes are not recognised, and the screen asks teachers to leave them out.
- When Claude's prices change, or for another Claude model, update `CLAUDE_PRICES` in `app/ai.py`.

## Exporting a school

A school admin can download everything as CSV files in one ZIP file, at the end of Setup (`app/school_export.py`). Question papers are left out, because each belongs to its teacher. The activity log records every download.

## Hosting

Read [docs/operations.md](docs/operations.md) before a real school uses the app. It covers going live, backups, restoring and alerts. [docs/security-review.md](docs/security-review.md) says what was reviewed and what is still open.

The API process must keep running for alerts to go out on time and for question papers to be written. On hosting that sleeps when idle, both wait until the next visit.

Serve the frontend and `/api` from the same address, for example with a rewrite rule. The session cookie is not sent across sites.
