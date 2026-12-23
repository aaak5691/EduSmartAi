# Security review, 23 December 2026

Claude, which also wrote the code, reviewed the code and its dependencies before the pilot. No hosted system exists yet, so hosting was not reviewed. Nobody independent has tested the app. Have that done before many schools rely on it.

**Result: no critical or high findings are open.**

## What was reviewed

| Area | How | Kept true by |
| --- | --- | --- |
| Sign-in | Read passwords, tokens, sessions, second step, invites and resets | `tests/test_accounts.py` |
| Permissions | Listed every route with the roles that may use it, then tried each role | `tests/test_access.py`. A new route fails it until it is listed |
| Isolation | Checked that every table has row-level security, and tried to cross schools | `tests/test_schools.py`. A new table fails it until it is listed |
| Secrets | Searched the whole Git history, the settings, the logs and error messages | `tests/test_pilot.py` |
| Browser | Looked for raw HTML, stored tokens and scripts from elsewhere | Content policy in the build |
| Dependencies | `pip-audit` and `npm audit` | Monthly, see [operations.md](operations.md) |

## Found and fixed

| Finding | Level | Now |
| --- | --- | --- |
| A wrong setting stopped the start with an error that printed other settings, secrets included | Medium | Values are left out |
| Database errors wrote values such as names to the log | Medium | Values are left out |
| One address could guess passwords for many accounts without a limit, and many sign-ins at once could use up memory and database connections | Medium | 50 failures in 15 minutes block an address, and at most 4 passwords are checked at a time |
| Behind a proxy, the activity log and any limit saw the proxy's address | Medium | `EDUSMART_TRUSTED_PROXIES`, counted from the end that visitors cannot forge |
| Development mode on a public address was not noticed, and its cookies were not limited to https | Medium | A warning at the start, and cookies follow the address |
| Requests had no size limit | Medium | 6 MB |
| Responses had no headers against caching, framing and type guessing | Low | Added to every response of the API |
| The list of API routes was public in production | Low | Turned off there |
| Cells starting with a tab or a line break could pass the check against spreadsheet formulas | Low | Covered |

## Open, all low

- **Pillow 13.0.0, CVE-2026-137940.** No fixed release exists yet. It concerns `ImageMath` with crafted TIFF files. The app does not use it and does not accept TIFF. Update when a release is out.
- **Locking someone out.** Five wrong passwords lock an account for 15 minutes, as US-1.2 asks, so a stranger who knows the email can cause that.
- **Recovery codes** cannot be renewed by their owner. The operator can reset the second step.
- **The sign-in limit** is counted in each API process and starts again after a restart. People in one school often share an address, so the limit is high.
- **Private notes.** Staff can type anything into free text, including details about a child that do not belong there.
- **An export** is a file with every child's details. The app logs who downloaded it, but cannot protect it afterwards.
