# BloodNet - Academic emergency response system

Django 5.2 / PostgreSQL / HTML / Bootstrap / HTMX.

## Windows PowerShell setup
1. Install Python 3.12 or 3.13 and PostgreSQL. In pgAdmin create a database named `bloodnet` (or run `CREATE DATABASE bloodnet;` in psql).
2. Open this extracted folder in VS Code. In PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

3. Edit `.env`: paste the generated secret into SECRET_KEY, set DB_PASSWORD to your PostgreSQL password, and confirm database settings. Keep DEBUG=1 for local use only.

```powershell
python manage.py migrate
python manage.py check
python manage.py test
python manage.py createsuperuser
python manage.py runserver
```

Open http://127.0.0.1:8000/. Sign in with your superuser email and password. For fictional demo accounts, optionally run (choose your own strong password):

```powershell
$env:DEMO_PASSWORD = 'replace-with-your-own-long-password'
python manage.py seed_demo
Remove-Item Env:DEMO_PASSWORD
```

Demo emails: admin@example.invalid, bank1@example.invalid, bank2@example.invalid, donor@example.invalid, volunteer@example.invalid. Never use demo data in production. Seed stock is fictional.

## SMTP
Set SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, SMTP_USER=your Gmail address, SMTP_PASSWORD=your Gmail app password. Without SMTP_HOST, emails are printed to the terminal. Never commit .env. Bootstrap and HTMX use CDN assets and require internet access.

## Workflow checks
Register donor and bank; approve bank as admin; add stock; submit receipt as donor and verify as bank; check account credits; request redemption and record physical issuance checks; create emergency request in bank city, accept and fulfil; create exchange between two banks and confirm both sides; create camp as admin and approve collaboration/participation. Test with distinct browser sessions.

## Inventory and request handling

- Adjust stock records signed changes. Removing units requires a reason. Use the issuance and exchange workflows for physical transfers.
- Redemption and exchange forms filter the bank list using stock at page load. The server checks inventory again. Authorization does not guarantee supply or grant medical clearance.
- Declining a pending emergency removes it from that bank's queue. If all active approved banks in the city decline, the requester receives a rejection notification. Only the assigned bank can see an optional callback number while the request is accepted. The requester can review their own number.
- Admins can open donation history from donor and camp details. Use the direction filter to separate incoming and outgoing exchanges.
- For expiry independent of page visits, schedule python manage.py expire_emergencies using the project environment.

## Verification scope

Run python manage.py test against a separate test database. Verify SMTP delivery, browser geolocation permissions, concurrent requests and physical issuance procedures before any operational use. This academic application does not certify medical eligibility or regulatory compliance.

### Repeatable workflow checks

Run `python manage.py test core.test_concurrency` with PostgreSQL to exercise simultaneous stock deductions, verification, reservation and emergency acceptance on separate connections.

On Windows with Chrome and Node installed, run `python browser_check.py` from the directory containing manage.py. The script uses an in-memory SQLite database, temporary uploads, fictional signed-in users and a local mail backend. It uses simulated coordinates to check nearby bank ordering and checks donation, redemption, emergency, exchange and camp forms in a mobile viewport and verifies persisted outcomes. It moves the test camp date after approval to simulate collection. Browser permission prompts, real device GPS, login and external email delivery are outside this script.


## Development checks

Run these commands from the directory containing `manage.py` with the project environment active.

```powershell
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
python browser_check.py
```

The PostgreSQL tests require permission to create a separate test database. The nearby search tests cover distance ordering, stock and approval filters, city fallback and incomplete coordinates.

Ruff is an optional development tool. Run `ruff check .` and `ruff format --check .` to verify Python style. Run `ruff format .` to apply formatting. The configuration in `pyproject.toml` excludes generated migrations.

## Location search

- On registration, profile and camp forms, enter an Indian address or PIN, select **Find address**, then choose a suggested point. **Show my distance** measures from the current device without replacing the destination. **Use my location** fills the destination from the device itself. Address search uses Nominatim only on explicit request. Configure GEOCODING_CONTACT_EMAIL and optionally GEOCODING_URL. The public service is intended for low-volume use. Use a dedicated service and shared rate limiting before scaling beyond one process.
- On Find Blood Banks, choose **Use my location** to update results as the device moves. The visible tab refreshes reported inventory every 30 seconds. **Clear location** stops tracking. City, bank name and PIN work without GPS. Radius filters exclude branches with missing coordinates. Distances are approximate straight-line kilometres. Google Maps opens separately for directions.
- OpenStreetMap listings are optional, user-triggered snapshots, separate from approved BloodNet banks. They include donation facilities, may be incomplete, and do not verify stock. Public lookup shares rounded coordinates with an Overpass server. Use HTTPS or localhost for geolocation.
- Run the browser checks with TEST_LIVE_ADDRESS=1 to also exercise a real public Lucknow lookup. The browser uses simulated coordinates for reproducibility.

## CI and Render demo

[CI runs](https://github.com/Pranjal-DBMS/bloodnet/actions/workflows/ci.yml) · [Open the Render Blueprint](https://render.com/deploy?repo=https://github.com/Pranjal-DBMS/bloodnet)

Pushes and pull requests to main run Django tests on PostgreSQL 16 and build the production application. The Linux runner starts Gunicorn and checks the database, login page, home page and static CSS. The baseline branch is preserved separately.

For the owner deployment, connect the GitHub repository to Render and select main. Review the Blueprint and confirm that both the web service and Postgres have the Free plan. Render generates the secrets and connects the database. Subsequent main deployments use After CI Checks Pass. Check the revision in Events and verify that /healthz/ returns HTTP 200 with status ok.

Set INITIAL_ADMIN_EMAIL to your own mailbox before first boot. On an empty database the start script runs `python manage.py bootstrap_demo_admin` using that email and the generated INITIAL_ADMIN_PASSWORD (24+ characters). Existing accounts are left unchanged. Sign in through the administrator portal. Change the password immediately, then remove INITIAL_ADMIN_PASSWORD from the service and Blueprint. No local users or stock are copied. Never commit credentials.

Use fictional data only. Free Postgres expires after 30 days, uploaded files are temporary, and this demo disables outbound email. Password reset delivery requires a separate mail provider. Back up any required test data before expiry. See [Render Free limits](https://render.com/docs/free).

### Recover the hosted demo administrator

In the Render web service, add a temporary environment variable named DEMO_ADMIN_RESET_PASSWORD.
Use a fresh, randomly generated password of 24 to 128 characters. Save and deploy the service.
Look for "Demo admin recovery applied" in the startup logs. Remove the variable and redeploy.
Sign in at /login/?portal=admin with admin@example.invalid and the new password.
Change it under Password after signing in. Keep passwords out of Git, chat and screenshots.

Only the active, original demo administrator is eligible. This operation invalidates existing
sessions for that account. A previously consumed recovery password cannot reset the account
again. The initial password variable only applies on a completely empty database.

### Change the administrator sign-in email

On Render, set BREVO_API_KEY and BREVO_SENDER_EMAIL in the private service environment.
Use a transactional API key and a sender verified in Brevo. Save and redeploy.
Both values together enable HTTPS delivery for notifications, OTP and password resets.
Test with a real mailbox and check transactional logs in Brevo. Demo .invalid addresses
cannot receive mail. Without Brevo, configure SMTP_HOST, SMTP_PORT, SMTP_USER and
SMTP_PASSWORD where SMTP is available. Production without either provider discards email.
Open Account Settings and select Change Email. Enter the current password.
Confirm separate codes from the current and new mailboxes within ten minutes.
Five incorrect attempts invalidate the codes. Wait one minute between requests.

For the original admin@example.invalid demo superuser only, generate a temporary
ADMIN_EMAIL_SETUP_KEY with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
Set it privately on the server, restart the app and enter it in place of the old
mailbox check. Verify the new mailbox, then remove the key and restart.
The demo password recovery command no longer applies after this change.
