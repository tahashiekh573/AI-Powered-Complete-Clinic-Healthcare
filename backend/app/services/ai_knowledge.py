"""Built-in product knowledge for Taha AI Assistant: how-to guides, troubleshooting and page context."""

HELP_ARTICLES: dict[str, dict] = {
    "patients": {
        "title": "Registering and managing patients",
        "steps": [
            "Open **Patients** in the sidebar and click **Add patient**.",
            "Fill in the required fields: first name and phone number. Date of birth, gender, email, address, blood group and emergency contact are optional but recommended.",
            "Optionally assign a doctor, then click **Save patient**. A Patient ID (e.g. PT-000123) is generated automatically.",
            "If the system says a patient with the same name and phone already exists, open the existing record instead — or tick *Create anyway* if it really is a different person.",
            "Open a patient to see tabs for Overview, Appointments, Medical records (clinical staff only), Billing, Notes and Documents.",
            "To remove a patient, use **Archive** (keeps history). Permanent delete is only possible for patients without appointments, invoices or records.",
        ],
    },
    "appointments": {
        "title": "Booking an appointment",
        "steps": [
            "Go to **Appointments** and click **Book appointment** (or click an empty slot in the **Calendar**).",
            "Search and select the patient, then choose the doctor. Department and service are optional.",
            "Pick a date — the available time slots for that doctor are shown. Greyed-out slots are booked, in the past or during time off.",
            "Set the duration and type, enter the reason for visit and click **Book**.",
            "The system blocks double-booking: if a slot is taken or outside the doctor's working hours you'll see exactly why.",
            "A confirmation is queued to the patient on every enabled channel (see Notifications → Delivery log for the real delivery status).",
        ],
    },
    "reschedule": {
        "title": "Rescheduling or cancelling an appointment",
        "steps": [
            "Open the appointment from **Appointments** or the **Calendar**.",
            "Click **Reschedule**, choose a new date and an available slot (you may also switch doctor), then confirm.",
            "To cancel, click **Cancel appointment** and give a reason — a reason is required.",
            "Only pending or confirmed (or cancelled / no-show) appointments can be rescheduled; checked-in or completed visits cannot.",
            "The patient is notified of the change if *Notify patient* is ticked.",
        ],
    },
    "reception": {
        "title": "Front desk: check-in, walk-ins and the waiting queue",
        "steps": [
            "Open **Reception** to see today's appointments with live status.",
            "Click **Check in** when a patient arrives — they get a queue number and the doctor receives an in-app notification.",
            "For patients without an appointment, click **Walk-in**, pick or register the patient and choose a doctor.",
            "The **Waiting queue** page shows who is waiting, who is with each doctor and wait times. It refreshes automatically.",
            "Use **Start** when the consultation begins and **Complete** when it ends. Use **Reassign** to move a patient to another doctor.",
        ],
    },
    "billing": {
        "title": "Invoices, payments and refunds",
        "steps": [
            "Go to **Billing** → **New invoice**, or open a completed appointment and click **Create invoice** to prefill the consultation fee.",
            "Add line items (consultation, services, products), discounts and tax. Tax defaults to the rate in Settings → Billing.",
            "Save as **Draft** or **Issue**. Issued invoices can receive payments.",
            "Click **Record payment**, enter the amount (partial payments are allowed), method and an optional reference. Never type full card numbers.",
            "Refunds require the *Authorize refunds* permission (owner/administrator by default) and a reason.",
            "Download the **PDF invoice** or a **receipt** for any payment from the invoice page.",
        ],
    },
    "doctors": {
        "title": "Adding doctors and managing schedules",
        "steps": [
            "Open **Doctors** and click **Add doctor**.",
            "Enter name, specialization, qualifications, experience, consultation fee and department.",
            "Set the weekly working hours (several periods per day are allowed). Default is Mon–Fri 09:00–17:00.",
            "Tick *Invite to sign in* and give an email to create a login for the doctor.",
            "On the doctor's profile use **Time off** to block leave; existing appointments in that period are flagged for rescheduling.",
            "Your plan limits how many active doctors you can add — see Subscription.",
        ],
    },
    "staff": {
        "title": "Inviting staff and setting permissions",
        "steps": [
            "Open **Staff** and click **Invite staff**.",
            "Enter the name, email and role (Administrator, Doctor, Receptionist, Nurse or Accountant).",
            "An invitation link is emailed. If email isn't configured, the link is shown so you can share it securely.",
            "Open a staff member to adjust permissions: grant extra permissions or revoke defaults of their role.",
            "Deactivating a user signs them out everywhere immediately; their history is kept.",
        ],
    },
    "settings": {
        "title": "Configuring the clinic",
        "steps": [
            "Open **Settings**. Tabs cover Clinic profile & logo, Business hours, Appointments, Notifications, Billing, Security, AI Assistant, Integrations, Roles and Data & backup.",
            "Time zone and currency are set in Clinic profile and affect appointments, reports and invoices.",
            "Appointment settings control default duration, slot interval, buffers and how far ahead patients can be booked.",
            "Integrations show which services (OpenAI, email, SMS, WhatsApp, payments) are configured on the server and how to set them up.",
        ],
    },
    "notifications": {
        "title": "Patient reminders and notification templates",
        "steps": [
            "Settings → Notifications: enable channels and set reminder timings (e.g. 24 and 2 hours before).",
            "Notifications → Templates: edit the text for confirmations, reminders, reschedules, cancellations, follow-ups and payment reminders. Use variables like {{patient_name}}.",
            "Notifications → Delivery log shows every message with its real status: sent, queued, failed or *not configured*.",
            "If a channel shows *not configured*, the server administrator must add the provider credentials (see Settings → Integrations).",
        ],
    },
    "medical_records": {
        "title": "Medical records",
        "steps": [
            "Only clinical staff (doctors, nurses, owners/administrators) can view or create medical records.",
            "Open a patient → **Medical records** tab → **Add record**, or use the Medical Records page.",
            "Record visit notes, observations, vitals, the clinician's assessment and plan, and attach documents.",
            "Mark a record *Confidential* to restrict it to its author, the treating doctor and administrators.",
            "Every view and change is written to the audit log.",
        ],
    },
    "inventory": {
        "title": "Inventory and stock",
        "steps": [
            "Open **Inventory** → **Add item** with SKU, category, unit, reorder level, cost and supplier.",
            "Use **Stock in / out** to record purchases, usage, expired items and adjustments — every change is logged.",
            "Items at or below their reorder level are flagged and the team is notified automatically.",
        ],
    },
    "reports": {
        "title": "Reports and exports",
        "steps": [
            "Open **Reports**, choose a report and a date range (Today, Last 7/30 days, This month or Custom).",
            "Group by day, week or month, and filter by doctor where available.",
            "Export as **CSV** or **PDF**, or use **Print**. Financial reports require the financial reports permission.",
        ],
    },
    "tasks": {
        "title": "Tasks",
        "steps": [
            "Open **Tasks** → **New task**, set a title, assignee, priority and due date.",
            "Assignees are notified. Move tasks between To do, In progress and Done; add comments to discuss.",
            "Every change is recorded in the task history.",
        ],
    },
    "login": {
        "title": "Login troubleshooting",
        "steps": [
            "*Incorrect email or password*: check caps lock and that you're using the email you registered with. Use **Forgot password** to reset.",
            "*Account locked*: after 5 failed attempts the account locks for 15 minutes. Wait, or reset your password to unlock immediately.",
            "*Please accept your invitation*: open the invitation email and set your password first. Ask your administrator to resend it if expired.",
            "*Account deactivated / clinic suspended*: contact your clinic owner or administrator.",
            "*Session expired*: sessions end after inactivity for security. Sign in again; tick *Remember me* on trusted devices.",
            "Not receiving emails? The server's email delivery may not be configured — ask your administrator to check Settings → Integrations.",
        ],
    },
    "errors": {
        "title": "Understanding common errors",
        "steps": [
            "**403 – permission**: your role doesn't include the action. An administrator can grant it in Staff → Permissions.",
            "**404 – not found**: the record was deleted or belongs to another clinic.",
            "**409 – conflict**: the action clashes with existing data, e.g. a double booking, an archived patient, or editing an invoice that already has payments. The message explains which.",
            "**422 – validation**: a field is missing or invalid — the message names the field (e.g. phone number format, end time before start time).",
            "**402 – plan limit**: your subscription plan's limit is reached. See the Subscription page.",
            "**429 – too many requests**: wait a minute and try again.",
            "**503 – not configured**: an integration (AI, email, SMS, payments) isn't set up on the server yet.",
        ],
    },
}

PAGE_CONTEXT: list[tuple[str, str, list[str]]] = [
    ("/dashboard", "Main dashboard with clinic statistics, charts and recent activity.",
     ["Show today's appointments", "Show this month's revenue", "Who is waiting right now?"]),
    ("/patients/", "A patient's profile page with tabs for history, records, billing, notes and documents.",
     ["How do I upload a document?", "How do I book an appointment for this patient?", "How do I archive a patient?"]),
    ("/patients", "Patient list: search, filter, register and manage patients.",
     ["Find patient Ahmed", "How do I register a new patient?", "Why can't I delete a patient?"]),
    ("/appointments/calendar", "Appointment calendar with day, week and month views.",
     ["Show today's appointments", "Help me reschedule an appointment", "Which doctors are free tomorrow?"]),
    ("/appointments", "Appointment list with booking, filters and status management.",
     ["Show today's appointments", "Help me reschedule an appointment", "Why was my booking rejected?"]),
    ("/doctors", "Doctor management: profiles, schedules, time off and performance.",
     ["How can I add a new doctor?", "Which doctors are available today?", "How do I set working hours?"]),
    ("/staff", "Staff management: invitations, roles and permissions.",
     ["How do I invite a receptionist?", "What can a nurse access?", "How do I deactivate a user?"]),
    ("/reception/queue", "Live waiting-room queue.", ["Who is waiting right now?", "How do I reassign a patient?", "How do I notify a doctor?"]),
    ("/reception", "Reception desk: today's arrivals, check-in and walk-ins.",
     ["Show today's appointments", "How do I register a walk-in?", "Who is waiting right now?"]),
    ("/billing/invoices/", "Invoice details: items, payments, refunds and PDF.",
     ["How do I record a partial payment?", "How do I issue a refund?", "How do I print a receipt?"]),
    ("/billing", "Billing: invoices, payments and outstanding balances.",
     ["Show pending payments", "Show this month's revenue", "How do I create an invoice?"]),
    ("/departments", "Departments management.", ["How do I add a department?", "How do I assign doctors to a department?"]),
    ("/services", "Services and fees.", ["How do I add a service?", "How do I change a consultation fee?"]),
    ("/medical-records", "Medical records (clinical staff only).", ["How do I add a visit note?", "Who can see confidential records?"]),
    ("/inventory", "Inventory and stock.", ["How do I record a purchase?", "Which items are low on stock?"]),
    ("/tasks", "Internal task management.", ["How do I assign a task?", "Show my open tasks"]),
    ("/notifications", "Notifications, templates and delivery log.", ["Why wasn't a reminder sent?", "How do I edit the reminder template?"]),
    ("/reports", "Reports and analytics with CSV/PDF export.", ["Generate today's appointment report", "Show this month's revenue"]),
    ("/settings", "Clinic settings and configuration.", ["How do I change business hours?", "How do I set the tax rate?", "Which integrations are configured?"]),
    ("/subscription", "Subscription plan, usage and limits.", ["What are my plan limits?", "How do I upgrade?"]),
    ("/audit-logs", "Security audit logs.", ["What does the audit log record?"]),
    ("/profile", "User profile, password and sessions.", ["How do I change my password?", "How do I sign out other devices?"]),
]

DEFAULT_SUGGESTIONS = ["Show me today's appointments", "Find patient Ahmed", "Show pending payments",
                       "How can I add a new doctor?", "Show this month's revenue", "Generate today's appointment report"]


def page_context(path: str | None) -> tuple[str, list[str]]:
    if path:
        for prefix, desc, sugg in PAGE_CONTEXT:
            if path.startswith(prefix):
                return desc, sugg
    return "General application page.", DEFAULT_SUGGESTIONS


def topics_index() -> str:
    return ", ".join(f"{k} ({v['title']})" for k, v in HELP_ARTICLES.items())
