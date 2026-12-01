# Taha Clinic Management System
### Smart Healthcare Management. Simplified.

An AI-powered, multi-clinic SaaS platform for running a clinic end-to-end: patients, appointments, reception and waiting queue, doctors, staff, billing, medical records, reminders, inventory, tasks, reports, and the built-in **Taha AI Assistant**.

| Layer | Stack |
|---|---|
| Frontend | Next.js 15 (App Router), TypeScript, Tailwind CSS, Recharts, lucide-react |
| Backend | Python 3.11, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic |
| Database | PostgreSQL (production) · SQLite (quick local dev / tests) |
| AI | Google Gemini (default) or OpenAI: tool calling, permission-aware, automatic model fallback |
| Other | ReportLab PDFs, SMTP email, Twilio SMS/WhatsApp, background scheduler, pytest |

---

## One-word launcher (Windows)

From any terminal (PowerShell or Command Prompt), type:

| Command | What it does |
|---|---|
| `clinic` | Starts the API and the web app in the background, then opens http://localhost:3000. They keep running after the terminal is closed. |
| `clinic stop` | Stops both |
| `clinic build` | Rebuilds the frontend after code changes, then starts |
| `clinic seed` | Resets the DEMO clinic data |
| `clinic logs` | Shows the last lines of `logs/backend.log` and `logs/frontend.log` |

`clinic.cmd` lives in the project root; a small shortcut in `%LOCALAPPDATA%\Microsoft\WindowsApps` (already on the user PATH) makes it available everywhere. On first run it creates the Python environment, installs packages and builds the frontend automatically.

## Quick start (local)

**Prerequisites:** Python 3.11+, Node.js 20+. Optional: PostgreSQL 14+.

### 1. Backend
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then set SECRET_KEY (and DATABASE_URL for PostgreSQL)
alembic upgrade head            # create the database schema
python seed.py                  # OPTIONAL: demo clinic with sample data (clearly labelled DEMO)
uvicorn app.main:app --reload --port 8000
```
API docs: http://localhost:8000/api/docs (Swagger) · http://localhost:8000/api/redoc

### 2. Frontend
```bash
cd frontend
npm install
npm run dev                     # http://localhost:3000
# production: npm run build && npm start
```
The browser only talks to the Next.js origin; `/api/*` is proxied to the backend (`BACKEND_URL`, default `http://127.0.0.1:8000`). Session cookies are first-party, and no API keys ever reach the browser.

### Demo accounts (after `python seed.py`)
Password for all: `Demo@12345`

| Role | Email |
|---|---|
| Clinic Owner | owner@demo.clinic |
| Clinic Administrator | admin@demo.clinic |
| Doctor | sara.ali@demo.clinic |
| Receptionist | reception@demo.clinic |
| Nurse | nurse@demo.clinic |
| Accountant | accounts@demo.clinic |
| Platform Super Admin | superadmin@tahaclinic.demo |
| Patient (patient portal, `/portal/login`) | patient@demo.clinic |

The demo clinics are flagged `is_demo`: the UI shows a banner and every PDF carries a "DEMO · SAMPLE" watermark. The seed also creates two smaller fictional demo clinics (Islamabad, Karachi) so the patient portal directory has choices. `python seed.py --reset` recreates all of them. To start fresh, register a new clinic at `/register`.

---

## Configuration (backend/.env)

See `backend/.env.example` for every variable. Key ones:

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | JWT signing key: long and random, **required in production** |
| `DATABASE_URL` | `postgresql+psycopg://user:pass@host:5432/db` (or SQLite for dev) |
| `AI_PROVIDER` | `gemini` (default) or `openai` |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS` | Gemini key from https://aistudio.google.com/apikey. If the main model is busy (503) or rate-limited (429), the fallbacks are tried automatically |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | Used when `AI_PROVIDER=openai`. Without a key the assistant shows a setup message, never fake answers |
| `SMTP_*` | Email for verification, password reset, invitations and patient reminders. **Gmail:** `smtp.gmail.com`, port 587, your Gmail address, and a 16-character App Password (https://myaccount.google.com/apppasswords) |
| `WHATSAPP_PROVIDER`, `META_WA_*` | Automatic WhatsApp via the official **Meta WhatsApp Cloud API** (default). Needs a Meta Business app, phone number ID, a permanent access token and, for reminders, an approved template with one `{{1}}` variable |
| `TWILIO_*` | Optional alternative for WhatsApp (`WHATSAPP_PROVIDER=twilio`) and for SMS |
| `PAYMENT_PROVIDER*` | Subscription payments, **disabled until configured** (upgrade requests are recorded, never charged) |
| `COOKIE_SECURE=true` | Required behind HTTPS in production |
| `APP_ENV=production` | Hides development-only helper links (e.g. reset/invite links shown when email isn't configured) |

**Unconfigured integrations are always reported honestly:** messages are logged with status `not_configured`, the Settings → Integrations tab shows what's missing, and nothing is ever reported as sent unless the provider accepted it.

---

## Features by module

- **Authentication**: clinic registration (clinic name/type, owner, email, phone, address, password), sign in/out, remember me, refresh-token rotation, forgot/reset password, email verification, change password, profile & avatar, active-session management, sign out everywhere, last login, account lockout after 5 failed attempts, idle auto sign-out.
- **RBAC**: Super Admin, Clinic Owner, Clinic Administrator, Doctor, Receptionist, Nurse, Accountant. 30 permissions with per-user grant/revoke overrides. **Enforced on the backend.**
- **Multi-tenant SaaS**: every query is scoped by `clinic_id` server-side; other clinics' records return 404. Plans: Free Trial, Basic, Professional, Enterprise, with limits on doctors, staff and patients. Includes a platform admin console.
- **Dashboard**: live stats from the database, appointment overview, weekly patients, 12-month revenue, doctor performance, recent patients, upcoming appointments, activity, tasks and notifications, with date filters (Today / Yesterday / 7 / 30 days / This month / Custom).
- **Patients**: auto-generated IDs, search, filters, sorting, pagination, duplicate detection, archive/restore/delete. Profile tabs cover overview, appointments, medical records, billing, notes, documents (content-validated uploads) and a history timeline.
- **Appointments & calendar**: booking with a live slot picker, **double-booking prevention** (doctor + patient, buffers, working hours, time off), and the full status lifecycle (Pending → Confirmed → Checked In → In Progress → Completed / Cancelled / No-Show). Also reschedule, history, and day/week/month calendar views.
- **Doctors**: profile, specialization, qualifications, fee, weekly schedule with split shifts, time off, availability, assigned patients, history, performance.
- **Staff**: email invitations, roles, permission overrides, departments, activate/deactivate (sessions revoked immediately), activity and security events.
- **Reception**: today's desk, check-in with queue numbers, walk-ins (existing or new patient), doctor notifications, a live waiting-room board with display mode, and reassign/start/complete actions.
- **Payment methods (Pakistan-ready)**: Cash, Card (Debit/Credit), Bank Transfer, JazzCash, EasyPaisa, SadaPay, NayaPay, Raast, Cheque, each toggled per clinic. Wallet transaction IDs (TID) are recorded as references, and clinic payment instructions (wallet numbers, IBAN) are printed on invoices, PDFs and WhatsApp reminders. *Payments are recorded by staff; online gateway checkout (JazzCash/EasyPaisa merchant APIs) needs merchant accounts and is not included.*
- **WhatsApp click-to-chat**: one-click WhatsApp buttons on appointments (reminder), invoices (payment reminder with how-to-pay) and patient profiles. These open WhatsApp with a ready message, need no API setup, and Pakistani `03xx` numbers are converted automatically. Fully automatic WhatsApp sending uses the Meta WhatsApp Cloud API (`META_WA_*`) or Twilio.
- **Billing**: invoices (consultation + services, discounts, tax), drafts, partial payments, authorised refunds, void, payment history, PDF invoices, printable receipts, payment reminders. Card numbers are rejected; only references are stored.
- **Notifications**: in-app notifications, editable templates (confirmation, reminder, reschedule, cancellation, follow-up, payment) for email, SMS and WhatsApp, configurable reminder timing, a delivery log with retry, and real test sends.
- **Medical records**: visit notes, vitals, clinician assessment/plan, confidential flag, attachments. Restricted to clinical staff, and **every view and change is audited**.
- **Reports**: appointments (daily/weekly/monthly), registrations, doctor performance, revenue, payments, cancellations, no-shows, service usage, inventory. Exports to CSV and PDF, plus print.
- **Inventory**: items, suppliers, purchases/usage/adjustments, stock history, expiry tracking, automatic low-stock alerts.
- **Tasks**: kanban board with drag & drop, assignment, deadlines, priority, comments, history. Includes a clinic activity feed.
- **Settings**: clinic profile and logo, business hours, time zone, currency, appointment rules, notifications, billing/tax/payment methods, security policy, AI settings, integration status, roles matrix, data export (JSON), backup configuration.
- **Audit logs**: sign-ins, failed logins, lockouts, record access, refunds, role/permission changes, exports. No clinical content or secrets are logged.
- **Patient portal** (`/portal`): patients create their own account, browse every clinic that is listed on the portal (search by city or speciality), open a clinic to see its doctors, timings and fees, open a doctor's full profile (qualifications, experience, languages, weekly hours, consultations, next free slot) and request a slot. Online bookings arrive as *Pending* (marked "Online" in the clinic's appointment list) and the owner, admins, reception and the doctor are notified. Patients can cancel upcoming bookings and download their appointment slip, invoices and payment receipts. A portal account uses its own token type and cookie, so it can never call staff endpoints; booking creates a separate patient record per clinic, never linked to an existing chart by email. Each clinic controls this under **Settings → Patient portal** (listed / online booking / about text).
- **Printed documents**: invoices, payment receipts and appointment slips are generated as real stationery: letterhead with logo, numbered document box, amount in words ("Rupees Four Thousand Five Hundred Only"), PAID / UNPAID / CONFIRMED stamp, QR verification code, signature block, clinic-local times.
- **Database explorer** (`/database`, owner and super admin only): browse every table read-only, search all columns, sort, view a full row and export any table to CSV. Owners see only their own clinic's rows; password hashes, tokens and keys are always hidden. CSV exports are audit-logged.

## Taha AI Assistant (Taha Bot)

A cute animated robot ("Taha Bot") sits in the bottom-right corner of **every page**. It blinks, floats, talks with a cute
voice (the browser's built-in speech synthesis, no API key), and its mouth moves while it speaks. The 🔊 button mutes or unmutes it, and the choice is remembered.
Signed-in staff tap it to open the AI chat. On public pages it gives tips. The chat has a 🎤 mic button for voice questions
in English or Urdu (Chrome/Edge).


A floating chat on every authenticated page, plus a full page at `/assistant` with chat history.

- **Context-aware**: knows the current page, the user's role and permissions, and the last error the user saw.
- **Tools**: appointments lookup, patient search (non-clinical fields only), pending payments, revenue, dashboard summary, waiting queue, doctor availability, appointment report (with PDF/CSV links), step-by-step help articles for every module, and page links.
- **Safe by design**: every tool re-checks permissions and is clinic-scoped. The assistant has **no access to medical record contents**, cannot execute changes (it *proposes* reschedule/cancel/confirm/check-in, and the user presses **Confirm**, which calls the normal permission-checked API), never claims success unless the API confirmed it, and refuses diagnoses and treatment advice.
- Rate-limited, can be disabled or restricted to guidance-only per clinic, and shows a clear setup message when no API key is configured.

## Security notes
- bcrypt password hashing; short-lived JWT access tokens plus rotating refresh tokens stored hashed.
- httpOnly SameSite cookies with a custom-header CSRF check; security headers on both apps.
- Pydantic validation on every input; friendly field-level error messages.
- Uploads are validated by magic bytes, stored with random names outside any public path, and served only through permission-checked endpoints.
- In-process rate limiting on auth and AI endpoints (use Redis for multi-instance deployments).
- Designed with healthcare privacy requirements in mind. **This software does not claim HIPAA/GDPR or other regulatory compliance**; that requires independent assessment of your deployment, hosting, contracts and processes.

## Background jobs
The API process runs a scheduler every 60 s for appointment reminders, follow-ups, payment reminders, low-stock alerts and message delivery. With multiple API instances, set `ENABLE_SCHEDULER=false` on all of them and run a single worker: `python -m app.services.scheduler`.

## Backups
`backend/scripts/backup.sh` runs `pg_dump` with retention (schedule it with cron). Also back up `UPLOAD_DIR`. Owners can export clinic data as JSON from Settings → Data & backup.

## Testing
```bash
cd backend && pytest -q        # 39 tests: auth, tenant isolation, RBAC, scheduling conflicts, billing, reports, AI honesty, uploads, CSRF
cd frontend && npm run typecheck && npm run build
```

## Project structure
```
backend/
  app/core/        config, database, security, permissions, deps (auth + tenant scoping), rate limiting
  app/models/      SQLAlchemy models (tenant, users, clinical, billing, operations)
  app/routers/     REST API per module (auth, patients, appointments, reception, billing, ai, …)
  app/services/    scheduling rules, appointments lifecycle, messaging, PDFs, AI assistant, scheduler, storage, audit
  alembic/         database migrations
  tests/           pytest suite
  seed.py          demo data
frontend/
  src/app/(auth)/  sign in, register, forgot/reset password, verify email, accept invite
  src/app/(app)/   all authenticated pages
  src/components/  UI kit, charts, domain pickers, forms, AI assistant, app shell
  src/lib/         API client (refresh + CSRF), auth context, hooks, formatting, theme, toasts
```

## Deployment checklist
1. PostgreSQL `DATABASE_URL`, long random `SECRET_KEY`, `APP_ENV=production`, `COOKIE_SECURE=true`.
2. `alembic upgrade head` on every release.
3. Run behind HTTPS, with the frontend and `/api` on the same origin (the Next.js proxy, or a reverse proxy routing `/api` to FastAPI).
4. Configure SMTP (required for password reset and invitations in production) and optionally OpenAI and Twilio.
5. Schedule `scripts/backup.sh` and back up the uploads directory.
6. Do **not** run `seed.py` against a production database.

---
© Taha Clinic Management System
