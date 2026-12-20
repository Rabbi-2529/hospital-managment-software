# Hospital Management System

Multi-tenant SaaS hospital management system built with Django.
Many hospitals run on one installation, each white-labelled with its own name, logo,
colour palette and subdomain.

Full build plan: [`docs/PROJECT_PLAN.md`](docs/PROJECT_PLAN.md) · Changelog: [`docs/CHANGELOG.md`](docs/CHANGELOG.md)

## Stack

Python 3.12 · Django 5.2 · PostgreSQL (prod) / SQLite (dev) · Bootstrap 5 ·
DataTables (server-side) · Select2 (AJAX) · FullCalendar · flatpickr · Bootstrap Icons · Chart.js · Celery + Redis

## Local setup

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements\dev.txt
copy .env.example .env     # then set SECRET_KEY
python manage.py migrate
python manage.py createsuperuser    # creates a PLATFORM owner, not a hospital user
python manage.py runserver
```

The database comes from one `DATABASE_URL` in `.env`:

| Environment | Value |
|---|---|
| dev | `sqlite:///db.sqlite3` |
| PostgreSQL | `postgres://user:pass@localhost:5432/hms` |
| MySQL | `mysql://user:pass@localhost:3306/hms` |

## Tests and lint

```powershell
pytest
ruff check . ; black --check . ; isort --check-only .
```

## How tenancy works

Every model holding hospital data inherits `apps.core.models.TenantOwnedModel`.

* The active hospital lives in a `ContextVar` (`apps/core/tenancy.py`), set per request by
  `TenantMiddleware` from `request.user.tenant`.
* `Model.objects` is scoped to that hospital and **fails closed**: with no active tenant it
  returns zero rows, never another hospital's rows.
* Saving tenant-owned data with no active tenant raises `TenantMissingError`.
* `Model.all_objects` and `bypass_tenant()` are unscoped and belong to `apps/platform/`
  only — tests fail the build if anything else uses them.
* Background jobs and management commands have no ambient tenant; wrap work in
  `tenant_context(tenant)`.

```python
from apps.core.tenancy import tenant_context

with tenant_context(hospital):
    Patient.objects.create(full_name="...")   # tenant stamped automatically
```

### Rules the test suite enforces

1. Every model in a business app is `TenantOwnedModel`, or is listed in
   `settings.TENANCY_EXEMPT_MODELS` with a reason.
2. No field is globally `unique=True` — uniqueness is a `UniqueConstraint` including
   `tenant`, so two hospitals can both issue `MRN-2026-00001`.
3. `all_objects` / `bypass_tenant()` appear nowhere outside `apps/core` and `apps/platform`.
4. A hospital cannot read another's rows, even by primary key.

## Creating a hospital

```powershell
python manage.py provision_tenant --name "Alpha General Hospital" --slug alpha `
    --admin-email admin@alpha.test --admin-password "change-me" --palette clinical-teal
```

Creates the hospital, its branding, nine standard roles, the starter master lists
(units, payment modes, discount reasons, service categories, VAT, document series and a
main branch) and an administrator who can sign in at `/accounts/login/`.

To furnish it with a plausible set of departments, wards, rooms, beds and priced
services for development or a demo:

```powershell
python manage.py seed_masters alpha --demo
```

## Master data

Nineteen lists — branches, departments, designations, the ward/room/bed estate, the
service catalogue and its per-branch price list, taxes, payment modes, shifts, holidays
and more — live behind one registry at `apps/masters/registry.py`. Each is a `MasterSpec`
naming its model, columns, form fields and import columns; the list, table, form, delete,
Excel import and export views are generic and read the spec. Adding a list is one
`register(...)` call.

Prices have exactly one home: the per-branch, date-effective `ServicePrice` list. A bed
charge is a `Service` like any other, reached through `BedType.service`.

Numbers (MRN, visit, admission, bill, receipt) come from `DocumentSeries.take()`, which
locks the row while it hands one out — two receptionists registering at the same moment
must not be given the same MRN.

ICD-10 is global rather than copied per hospital. Load it once per installation:

```powershell
python manage.py import_icd10
```

With no `--file` it loads the short Bangladesh-weighted starter set bundled with the
project. Point it at a full WHO or national release for production; re-running it
updates rather than duplicates.

## Patients

Registration assigns an MRN automatically and checks for duplicates before saving —
matching on national ID, name and date of birth, and phone, with the strength of each
match shown rather than acted on (families share a phone number). Two records of one
person can be merged: nothing is deleted, the losing MRN keeps pointing at the record
that survived, and the merge is recorded with who did it and why.

Where a date of birth is not known, enter an age instead. The record stores a date
derived from it and marks it estimated, so ages display as `~41 y` and every calculation
still has a real date to work from.

The patient record carries a 360° timeline. Later phases add to it from their own apps:

```python
from apps.patients.timeline import TimelineEvent, register_source

register_source("opd_visit", "OPD visits", fetch, permission="opd.view_visit")
```

`fetch(patient, limit)` returns `TimelineEvent`s. A source that raises is skipped with a
note on the page rather than taking the record down with it.

## Theming

Every colour on every screen is a CSS custom property written onto `:root` from the
hospital's active palette. **No literal colour appears in `static/css/` or in any
template** — a test enforces it — so changing a palette in *Settings → Appearance*
restyles tables, dropdowns, calendars, charts and printed reports together.

- 10 built-in palettes live in `apps/branding/presets.py` (code, not data).
- A hospital clones one to get a `ThemePreset` it owns and can edit.
- Light/dark/system per hospital, overridable per staff member.
- Palettes are contrast-checked against WCAG AA before they go live.

## The menu and the calendar

The sidebar works like MediPOS's: headings (Patients, Clinical, Pharmacy & store...) over
sections, each section one line with an icon whose pages fold open underneath; only the
section of the page you are on starts open. The headings and icons are `MENU_GROUPS` and
`ICONS` in `apps/core/navigation.py`; a new section that is not placed there shows under
**More** until it is. Ctrl K finds pages by name as well as patients and staff.

Every date, month, time and date-and-time field gets a calendar in the hospital's colours
(`HMS.initDatePickers`). The form still sends `2027-01-12`, so forms need no change; add
`data-native` to an input to keep the browser's own picker.

## English and Bangla

Everyone picks English or বাংলা in the top bar; it is kept on their account, and a hospital
sets the language new staff start in. The menus, pages, messages, calendars and the
JavaScript's own words follow. Patients and staff can have their name in Bangla as well
(`name_local`). After changing text in the code:

```powershell
python manage.py translations extract
python manage.py translations compile
python manage.py translations stats
```

`extract` adds new strings to `locale/bn/LC_MESSAGES/django.po` and keeps what is already
translated; a test fails while any string has no Bangla or a placeholder differs. The
Bangla was written by machine and wants a read by a native speaker.

## Subscriptions and access

A hospital's access state is **derived, never stored** — computed from its lifecycle,
trial end and paid-until date, in Python for a single hospital and in SQL for a list.
A test runs both over the same matrix and asserts they agree.

| State | Meaning | What staff can do |
| --- | --- | --- |
| `trial` | Inside the trial window | Everything |
| `active` | Paid up | Everything |
| `grace` | Just past the end date | Everything |
| `expired` | Past the grace window | **Read only** |
| `suspended` | Stopped by the platform | Billing screen only |
| `pending` | Created, never activated | Billing screen only |

Expired hospitals keep read access deliberately: withholding a patient's records over a
late invoice would be indefensible, and in places unlawful.

**A plan's modules decide what a hospital has.** Menus, pages, dashboard tiles, reports and
permissions outside the plan are gone, and a page reached by its address says "Not in your
plan". `APP_MODULES` in `apps/subscriptions/features.py` says which module each app (or
model) needs; a hospital with no plan has everything. The **Pharmacy** plan is for medicine
shops: sign-up asks for a shop name, and the shop sees the pharmacy, its stock, suppliers and
customers, with no patients, wards or doctors.

## The platform console

`apps/platform/` is the only app allowed to look across hospitals. It manages plans,
subscriptions, invoices and payments, shows MRR / ARR / churn / receivables, carries
announcements and a support inbox, and can **view a hospital as its staff see it** —
read-only, banner on screen throughout, and recorded where the hospital itself can read
the record.

## Signing up

`/` is the marketing site. A visitor picks an address, confirms their email, chooses a
password and a palette, and lands in a branded, working hospital on a trial. Nothing is
created until the email is confirmed, so nobody can take an address in someone else's
name.

```powershell
python manage.py seed_plans
```

## Doctors and the rota

A doctor is a staff user with a clinical profile, so add the user first
(**Staff & users**), then the doctor (**Doctors & staff -> Doctors -> Add a doctor**).
Fees live on the doctor, not in the service price list: two consultants holding the
same clinic charge differently.

Clinic hours are a weekly pattern -- "Tuesdays 17:00-20:00 at this branch" -- and the
bookable slots are worked out from that on the day, minus any leave. Part-day leave
closes only its own hours.

The duty roster covers everybody, not just doctors. Write a fortnight at a time with
the date-range form rather than a day at a time.

## Appointments

**Book an appointment** picks the patient and doctor, then shows that doctor's free
slots for a day; full and past slots stay visible, greyed, so the front desk can see
*why* a time is unavailable. The calendar is a time grid filtered by doctor, and
dragging an appointment reschedules it through the same checks as booking.

**OPD queue** is the working screen: expected, waiting, with the doctor, seen.
Checking a patient in issues a token that restarts each day for each doctor at each
branch. **Waiting hall board** is meant for a screen on the wall -- it shows tokens
and first names only, refreshes itself, chimes and flashes when a new token is called (the
sound can be switched off on the board), and counts in Bangla numerals in Bangla.

Reminders are queued when an appointment is booked, a day and two hours ahead, and go out
with the other messages. See **Messages to patients** below.

## Consultations

**My clinic** lists a doctor's waiting patients and unfinished notes, and opens a note
for a walk-in. The note is one page: complaint, examination, diagnosis, prescription,
investigations and plan. **Sign** closes it; after that it is amended, with a reason.
From a signed note, send investigations to the laboratory, issue a certificate, or
print the prescription on the hospital's letterhead.

## Laboratory

Set up tests under **Test catalogue** first: each test needs at least one parameter,
and a parameter needs a reference range before its results can be flagged. Then an
order moves through collect, enter, verify and release on the **Worklist**.

Lab Technicians enter results; only the **Pathologist** role can verify, release or
correct a released result. Doctors see values once a report is released.

## Deploying a release that adds models

New models mean new permissions, and roles are seeded when a hospital is provisioned —
so a hospital that existed before the release has an admin role that cannot reach
anything the release added. Run this after every such deployment:

```powershell
python manage.py sync_roles
```

It refreshes the Hospital Admin role of every hospital and leaves roles a hospital has
tuned for itself alone. That means doctors, nurses and other staff in an existing
hospital **cannot open new modules yet**. To give the standard roles their usual access:

```powershell
python manage.py sync_roles --create-missing --standard-roles
```

This only adds, and only for modules a role has no access to at all. If a hospital
closed a module to a role on purpose, it would be reopened, so check with them first.

## Inpatients

The scheduler (Celery beat) runs this at 00:15. Without beat, run it from cron nightly, soon
after midnight. It posts one bed and nursing charge for each
midnight in the hospital and the consultants' visits, and lets go of beds held too long.
Running it twice posts nothing twice:

```powershell
python manage.py post_ipd_charges
```

## Emergency and theatre

**Emergency board** shows who is here, sickest first, and refreshes itself. Reception puts
somebody on it with a complaint and a sex; a nurse triages; **Admit them** opens the
admission form. Operations are asked for by a doctor and given a theatre by the **Theatre
Manager**. Set up the operations you do, with their package prices, under **Operations we
do**, and adjust the safety questions under **Safety checks**.

## Pharmacy

Count in what is already on the shelf under **Stock > Opening stock**; everything after that
comes in as a delivery. Stock is counted in single units, so set "units in a pack" and the
barcode on each medicine. The **Counter** takes a scan, a prescription or an inpatient.

**Medicine catalogue** holds DGDA's register (about 41,000 medicines) for every hospital to
pick from; ticked ones join the hospital's own list, linked rather than doubled when the
same medicine was typed in by hand. Load or refresh it with:

```powershell
python manage.py import_catalog --dgda
```

**Barcode labels** prints shelf labels with the price, the rack in that store and a barcode.

**Till** is the full-screen counter for a queue at the window: scan or search, sell by the
piece, strip or box, first to expire unless a batch is chosen, a discount per line or on the
sale (with a reason), the store's VAT and rounding, payment in parts (cash, card, bKash,
Nagad, bank) with the change, baskets put aside and taken back, and a 58 mm, 80 mm or A4
receipt. F2 search, F4 put aside, F6 baskets put aside, F9 take payment, Esc clear. It sells
only into an open **Cash register**: open it with the float, and close it by counting the
drawer, which prints the Z report. It is the same drawer as the billing counter's shift.

**Customers** are the shop's regulars, with or without a patient record: a credit limit, a
usual discount the till gives without asking why, loyalty points (earned and spent at the rate
in **Till settings**), and an account. At the till, pick them by name or phone; leave part of
the bill **on account**, within their limit, or pay part with points. Their page shows the
account line by line, takes a payment into the open register, and prints a statement.
**Promotions** take a percentage off chosen medicines, a category or everything between two
days, by themselves at the till. **Quotation** (F8) prints the basket with a barcode; scanning
it later rings it up once. After a sale the till can text the customer a signed link to their
bill, which opens without signing in.

**Running out** shows how fast each medicine sells, how long it will last and what to order;
"Draft an order" fills those amounts in. **Expiry** writes off expired batches or sends them back
to who supplied them, and **Written off** reports it at cost. **Stock counts** print a sheet,
take what was counted (the shop keeps selling), and post only the difference, with its value
found and missing. **Stock requests** ask another store for stock; the store asked sends what it
can as a transfer, or refuses and says why.

**Without internet** the till keeps selling. It keeps a copy of its store's shelves on the
computer (fresh every five minutes) and the page itself, so it opens and searches with the line
down. A sale made then is kept on the computer, with a slip to print, and sent by itself when the
line is back, into the open register of whoever made it, at the time it was sold. A sale sent
twice is one sale. What needs the server (a customer's account, points, a quotation) waits for
it. A sale the server refuses, because a price moved or another till sold the last pack, stays
under "waiting to be sent" with the reason: put it back in the basket, or remove it. The
register page warns before it is closed while sales are still waiting. The browser keeps the
page only over https (or on localhost).

**Shop reports**, under Reports > Pharmacy: the shop day by day with its profit, how customers
paid, profit on each bill, sales by who sold them, cash registers, what customers owe, what the
shop owes suppliers, what came in from suppliers, and stock by kind of medicine.

**Moving from MediPOS.** In MediPOS, write out its data:

```powershell
python manage.py dumpdata tenants.tenant outlets.outlet items stock.batch stock.batchstock suppliers.supplier suppliers.supplierledgerentry customers.customer customers.customerledgerentry --output shop.json
```

Then bring one pharmacy, and one of its outlets' stock, across (try it with `--dry-run` first):

```powershell
python manage.py import_medipos shop.json --tenant your-shop --shop lazz-pharma-demo --outlet 1
```

Medicines, suppliers and customers already here are matched, not doubled, so running it twice
brings nothing twice. Stock comes in as opening stock at its cost; expired batches stay behind;
what suppliers are owed becomes one bill, MEDIPOS-OPENING; what customers owe becomes what they
owed when they started.

## Store and assets

A ward asks under **Requisitions**; the **Inventory Manager** approves and hands over. Put
what is already there in under **Store stock > Opening stock**, and set a minimum for
whatever must not run out. **Assets** holds the register, the repairs and the contracts.

## Patient billing

Whoever takes money first opens **My counter** with what is in the drawer, and closes it by
counting. **Billing desk** lists who has been seen and not billed. Open the patient, tick
the charges, and take the money on the bill.

Before going live: price the services, put insurers under **Insurers and employers** and
link each patient's policy to one, set up **Packages**, and add commission rules on each
doctor's page. Use the **Cashier** role for the counter; discounts over their ceiling,
refunds and credit notes are for the **Accountant**.

## Blood bank and ambulance

Set the charge for each component under **Blood components**, and the least to keep on the
blood bank's front page. Blood already in the fridge goes in under **Blood stock > Bring in from another bank**.
Put drivers and vehicles in, with each vehicle's rates and the dates its papers run out.

Every few hours, put back blood that was held for a patient and not used (beat does it at half
past every third hour):

```powershell
python manage.py tidy_blood_bank
```

## HR and payroll

Check the leave types and the **Standard** salary structure first: they start from the Labour
Act and a common split, not from your rules. Add each person, give them a shift and a salary,
and choose their sign-in if they have one. Export the attendance machine's log as CSV and
upload it under **Attendance > Read the machine**.

Without a machine, staff check themselves in and out: anybody whose sign-in is joined to their
staff record gets a **Check in** card on the dashboard and on **My attendance and pay**. It is a
clock time like the machine's, so the day, lateness and overtime come out the same way. **HR
today** lists who is in now.

At the end of the month settle leave and overtime, then **Payroll**: HR makes it up, an
administrator approves it, the accountant pays it.

Just after midnight, close the sign-in of whoever has left (beat does it at 00:20):

```powershell
python manage.py close_staff_accounts
```

## Accounts

Double-entry books, rebuilt from MediPOS's. Each way of paying (cash, card, bKash, the bank) is a
money account, and every document that moves money or stock posts its own balanced entry: bills,
payments, deposits, refunds, credit notes, write-offs, insurers' payments and commission;
pharmacy sales, returns, customers' dues, suppliers' bills, payments and returns; medicine and
storeroom stock a day at a time, at cost; payslips and staff loans. Expenses, other income,
money moved between accounts and corrections are entered under **Accounts**. The trial balance,
profit and loss, balance sheet, cash and bank, and where the money went are in the report centre
under **The books**.

A business that switches the books on later, or after `import_medipos`, makes them from what is
already there with **Make the books afresh**, or:

```powershell
python manage.py rebuild_books --tenant <slug>
```

## Plans of their own

Besides the hospital plans and the pharmacy-only plan, Inventory, HR and payroll, and Accounts
are each a plan of their own (`seed_plans`; the prices are placeholders). A business on one sees
only that part: its menu, dashboard and reports. Within it each person sees what their roles
allow, and the hospital or shop administrator sees all of it.

## Reports and dashboards

Everybody's dashboard shows the figures their role may see. **Reports** holds the rest: choose
the dates, the branch, and a department or doctor, then print it or take it as Excel or CSV.
**Email it regularly** sends a report every day, week or month to members of staff who may open
it themselves; that is asked again each time, so somebody who changes jobs stops getting it.

## Messages to patients

Under **Online and messages**, set up an SMS, WhatsApp or email account in **SMS and email
accounts** and send a test. **What messages say** has the wording, message by message. Until
there is an account, messages are written down as not sent, with the reason. Email goes through
the installation's own mail server (`EMAIL_HOST`) where a hospital has none of its own.

## Patient portal

Open it in **Portal settings**. It lives at `/portal/<slug>/`, and at `/portal/` on a hospital's
own address. Only doctors with **show on the public site** ticked can be booked.

A patient makes an account with a code sent to their phone or email. To see a record they
give its patient number and date of birth, and the phone or email has to be the one on that
record. Everybody else needs a code from **Online access** on the patient's page. A report with
a critical result is held back until somebody has spoken to the patient.

To take payments, choose SSLCommerz or Stripe, enter the account, and say which payment mode
receipts should show. Leave **take real money** off until a test payment has come through.

## REST API

For another system (an accounts package, the hospital's website, a mobile app) to read and change
one hospital's records. The plan has to include **REST API**, or the platform console has to allow
it. An administrator then makes keys under **Other systems > API keys**, sees the apps staff signed
in to under **Apps signed in**, and adds addresses to tell under **Webhooks**.

The key decides the hospital. A key may only do what the person who made it may do. The calls are
described at `/api/docs/`; `docs/API.md` is the handbook for whoever connects to it.

## Jobs that have to run

With Celery, start a worker and beat; the schedule is in `config/settings/base.py`. Without it,
run these from cron instead. Not both.

| When | Command |
| --- | --- |
| Every minute | `python manage.py send_messages` |
| Every minute | `python manage.py send_webhooks` |
| Every ten minutes | `python manage.py check_online_payments` |
| Each hour from 6 to 9 in the morning | `python manage.py send_reports` |
| Once a morning | `python manage.py send_daily_messages` |
| 00:15 each night | `python manage.py post_ipd_charges` |
| 00:20 each night | `python manage.py close_staff_accounts` |
| Every three hours | `python manage.py tidy_blood_bank` |

A hospital that existed before these modules needs its stores, its theatre, the new document
numbers and the new permissions once:

```powershell
python manage.py seed_masters <slug>
```

```powershell
python manage.py sync_roles --slug <slug> --create-missing --standard-roles
```

## Security and the audit trail

- **Audit trail** (`apps/audit`): every save and delete of the system's own models is written down
  with who, when, the address, the page, and each changed field before and after. Opening a
  patient's record or a consultation, and every report or list download, is written too (the same
  person opening the same record within ten minutes is one line). Administration → Audit trail;
  a deleted row can be put back from its line. Passwords and keys are never written, only that
  they changed. What bypasses `save()` (`update()`, `bulk_create`) is not seen.
- **Sign-in:** eight wrong passwords for an address, or forty from one place, in fifteen minutes
  stop the tries for that stretch; the blocked try is in Login activity.
- **Sessions** end after `SESSION_IDLE_MINUTES` (30) without use, and after ten hours regardless.
- **Headers:** a content-security policy (this site and the two CDNs), `Referrer-Policy`,
  `Permissions-Policy`; production adds HSTS, secure cookies and the HTTPS redirect.
- **Uploads** are checked by what is inside them, not their name, against `UPLOAD_MAX_MB`, and
  given to `UPLOAD_SCANNER` (`apps.core.uploads.clamd` for ClamAV) if set. They are served only
  through `/media/`, which hands a file to someone signed in to its hospital (logos and doctors'
  photos to anyone); behind nginx or Caddy the proxy sends it after Django says yes.
- **Encrypted fields** (`apps/core/crypto.py`): national IDs, passport and bank account numbers,
  and gateway passwords and keys are stored as `fernet:` tokens and read back as text. A national ID
  is searched by a keyed fingerprint, so only the whole number finds a patient. Keys come from
  `FIELD_ENCRYPTION_KEYS` (newest first) and `FIELD_DIGEST_KEY`; without them, development derives
  both from `SECRET_KEY`. After a new key goes in front, `python manage.py rotate_field_keys`.
- **Isolation:** `tests/test_isolation_sweep.py` opens every page and every CSV download as
  another hospital's administrator and looks for the first hospital's names; with the API sweep,
  the manager checks and the file tests, that is the cross-tenant suite.

## Backups and one hospital's data

```powershell
python manage.py backup_db --media      # into BACKUP_DIR, on a 7-day / 4-week / 6-month rota
```

```powershell
python manage.py restore_drill          # restores the newest copy somewhere harmless and compares
```

```powershell
python manage.py tenant_export --tenant <slug>          # its rows as JSON and its files, in a zip
```

```powershell
python manage.py tenant_purge --tenant <slug> --confirm <slug>   # deletes it for good
```

## Deploying and demo data

`docs/DEPLOY.md` covers Docker Compose with Caddy, or systemd with nginx; wildcard DNS and
certificates; hospitals' own domains; the zero-downtime deploy script; backups. `docs/USER_GUIDE.md`
is written by role, `docs/TENANT_ONBOARDING.md` for bringing a hospital on.

```powershell
python manage.py seed_demo --tenants 3
```

makes three furnished demo hospitals (`lakeview`, `greenvalley`, `sunrise`): 40 staff, 500 patients,
a month of clinics, lab orders, bills and stock each. Never on a live database.

## Licence keys

Every copy of the system needs a licence key in force. A key is signed with a private key
only the vendor holds and checked by the copy itself, with no internet needed. It says who
the copy is licensed to, until when, which modules, and how many hospitals, branches and
staff accounts it may have.

| Licence | What happens |
| --- | --- |
| In force | Everything the key allows; a notice in its last 30 days |
| Expired, within `LICENCE_GRACE_DAYS` (14) | Still works, with a warning to renew |
| Expired longer, missing, or not valid | **Read only**: every record opens and prints, nothing new is saved, no hospital can be added |
| A module not on the key | Gone for every hospital on the copy |
| At a limit | Adding one more hospital, branch or staff account is refused with a reason |

Install a key in the console (**Operations → Licence**), with `manage.py install_licence <key>`,
or by setting `LICENCE_KEY`. A development copy runs without one (`LICENCE_REQUIRED` is off in
`config/settings/dev.py`).

**Issuing keys (the vendor only).** Once, make the signing key; it is written outside the
project and its public half goes into `apps/licensing/vendor.pub`, which ships with every copy:

```powershell
python manage.py licence_keypair
```

Then a key per installation:

```powershell
python manage.py issue_licence --to "City Hospital" --months 12 --hospitals 1 --users 80 --modules opd,ipd,lab,pharmacy,billing
```

`--modules all` (the default) gives every module; a limit of 0 means none. Keep the signing key
backed up offline: lose it and no copy already out there can be given a new key; leak it and
anyone can issue them. A key cannot be cancelled once given, only left to expire, so issue
them for a year or less. And a key stops honest misuse, not someone who changes the code.

## Apps for phones and computers

The site installs as an app from the browser: staff get the whole system, patients the
portal, each with its own icon. `clients/` holds the store apps built on it: **Hospital**
and **My Hospital** for Android and iPhone, and **Hospital** for Windows, macOS and Linux.
They open on a page that asks for the server's address, then show the hospital's own
pages, with printing, downloads and the camera. GitHub builds all of them
(`.github/workflows/apps.yml`); `clients/README.md` covers building, signing and the
stores.

## Status

Every phase of the plan is complete: 0 through 24, the MediPOS merge (M1 to M6), and plans of
their own with check-in and the books (P1 to P3). `docs/CHANGELOG.md` lists what each phase
left short of the plan.

Four questions from the plan are still open: Postgres or MySQL,
which BD-specific fields are required (NID, BMDC, MLC), which SMS and payment gateways,
and what the plan pricing should actually be.

Vendor assets (Bootstrap, Bootstrap Icons, jQuery, DataTables, Select2, FullCalendar, flatpickr, Chart.js) load from
a CDN and should be vendored locally before deployment.
