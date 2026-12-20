# Changelog

## A new public website, and the system's own colours (2026-12-20)

- **The public website** (home, features, pricing, contact, sign-up) is redesigned: dark, with
  large headlines, numbered sections, pill buttons and a soft glow in the system's colour.
- **Console -> Settings -> System name and logo -> Colours** chooses the palette of everything
  that belongs to no hospital: the console, the sign-in page and the public website. Each server
  chooses its own; each hospital keeps its own colours. New palette: **Studio Violet**, the
  default.
- **Apps on the website:** a "Works on" row of platform logos under the main buttons, and an
  Apps section with a tile each for the web application, Android, iPhone and iPad, and Windows,
  macOS and Linux: each with its logo, name and a line on what it is. Downloads stay on the
  hospital's own Get the app page.
- **Big app builds upload from the console:** nginx takes up to 400 MB on the Apps to download
  page (30 MB everywhere else), so a desktop installer no longer stops with "413 Request Entity
  Too Large". `install.sh` adds this to a server's existing nginx site on its next update.

## Get the app (2026-12-20)

- **Get the app** in every hospital's top bar and menu, for the administrator and every member
  of staff: install the system from the browser, download the Android app or the computer
  app, the server address to type into an app, and the patient portal's address and the
  patient app to give to patients.
- **Settings -> Apps to download** in the console: upload each app (staff Android, Windows,
  macOS, Linux, patient Android) or give a link to one too big to upload. A file is checked
  to be the kind its name says; a new build replaces and deletes the old one. On the server,
  `manage.py app_downloads put staff_windows Setup.exe --app-version 1.0` puts a big installer
  in place without the upload limit.

## PostgreSQL fixes and demo records in every menu (2026-12-20)

- **Fixed:** on PostgreSQL, taking the next number (MRN, bills, receipts, admissions...) failed
  with "FOR UPDATE cannot be applied to the nullable side of an outer join", so registering a
  patient gave a 500. Every row lock now covers only its own table.
- **Fixed:** the hms.iglweb.com update script reloaded the web service, and gunicorn went on
  serving the release it started from. It restarts it now.
- **Fixed:** the payroll list showed the total with nine decimals.
- `seed_demo` (and `seed_demo --into SLUG`) fills every menu: consultations, imaging, emergency
  and medico-legal cases, admissions, medicine rounds, discharges and a death, operations,
  blood bank, ambulance, pharmacy sales, customers, quotations, orders and supplier bills,
  refunds, credit notes, insurance claims, packages, commission, store and assets, the duty
  roster, staff records, attendance, leave, overtime, a paid payroll, loans, expenses, money
  moved, messages (nothing is sent) and online accounts (nobody can sign in to them).
  Running it again on a hospital adds only what is still missing.
- The tests can run on PostgreSQL: `TEST_DATABASE_URL=postgres://... pytest`.

## Console: passwords, system name and logo, a clearer menu (2026-12-20)

- **New hospital** takes the first administrator's password, and every hospital's page has
  **Set a sign-in password** for any of its accounts, so nobody waits for a reset email on a
  server whose email is not set up yet. Only platform staff with `accounts.change_user` see it.
- **Settings -> System name & logo** in the console: the system's own name, short name, tagline
  and logo (and one for dark backgrounds). The sign-in page, the console and every page before a
  hospital is known use them; inside a hospital its own Branding still wins. The logo is served
  to everyone, since it is on the sign-in page.
- The console's menu has icons, like the hospital menu, and keeps **Hospitals** highlighted on a
  hospital's action pages.

## A server of our own: hms.iglweb.com (2026-12-20)

- `deploy/server/hms-iglweb.sh` installs or updates the system on an Ubuntu 24.04 server that
  already runs other sites behind nginx: its own user, database (`hms_app`), Redis database (5),
  port (8031) and nginx site, a Let's Encrypt certificate, and the licence key. It stops instead
  of changing anything another site uses.
- **Fixed:** on a systemd install, uploads were saved inside the code folder while nginx looked
  for them in `/srv/hms/media`, so they never showed, and a new release would have lost them.
  `MEDIA_ROOT` and `STATIC_ROOT` can now be set, and the script puts both outside the code.

## Help & guide in the app (2026-12-20)

- **Help & guide** in every hospital's menu (`/guide/`): ten chapters written for the hospital's
  administrator, from first sign-in and setting up the hospital to a patient's visit, money,
  pharmacy, payroll, reports, the apps and what to do when something is not right. Each step
  says where it is in the menu and links there when the reader may open it. English and Bangla;
  prints cleanly. The content is `apps/core/guide.py`.

## Licence keys (2026-12-20)

- **Every copy needs a licence key** (`apps/licensing`). Keys are signed (Ed25519) by the vendor
  and checked offline against `apps/licensing/vendor.pub`. A key carries the licensee, expiry,
  modules, and limits on hospitals, branches and staff accounts.
- **Without a key in force the copy is read-only**, through the same doors as an expired
  subscription: pages, the API and the portal. Records always open and print. After expiry a
  key keeps working for `LICENCE_GRACE_DAYS` (14) with a warning.
- Modules outside the key are gone for every hospital; adding past a limit is refused with a
  reason. Creating a hospital needs a key in force.
- Console page **Operations → Licence**: what is in force, used against allowed, install a key,
  keys installed before. Commands: `licence_keypair`, `issue_licence`, `install_licence`.
- **Upgrading a running copy:** it becomes read-only until a key is installed. Issue one and set
  `LICENCE_KEY` (or run `install_licence`) as part of the upgrade, or set `LICENCE_REQUIRED=false`.
- Development and tests run without a licence (`LICENCE_REQUIRED` off).

## Apps for phones and computers (2026-12-20)

- **Installable from the browser.** Two manifests and icons: the staff app (scope `/`) and the
  patient app (the portal, scope `/portal/`). A service worker keeps the stylesheet, scripts,
  icons and a "no connection" page; it never keeps a page or an answer from the server.
- **Android and iPhone** (`clients/mobile`, Capacitor 7): *Hospital* for staff and *My Hospital*
  for patients. A first page finds and remembers the server (`/.well-known/hms-app.json`);
  Print, downloads into Downloads, the back button, the camera and a hospital network's own
  `http://` server work. English and Bangla.
- **Desktop** (`clients/desktop`, Electron): *Hospital* for Windows, macOS and Linux, with
  printing, the camera, a window per receipt, and outside links in the computer's browser.
- **Builds on GitHub** for all of them (`.github/workflows/apps.yml`), unsigned.
- **Use another server** on the sign-in page, shown only inside the apps.
- Not done: store signing and listings, push notifications, saving a CSV on an iPhone.
  Capacitor 7 because this computer has Node 20; Capacitor 9 needs Node 24.

## Nightly jobs on the scheduler (2026-12-19)

- Celery beat now runs the inpatient charges (00:15), closes leavers' sign-ins (00:20) and puts
  back held blood (every three hours). They had been cron-only, so a server run as the deploy
  guide says never ran them. Each goes one hospital at a time; the `manage.py` commands stay
  for cron. Appointment reminders already went with every minute's messages.

## Design pass: forms and lists (2026-12-19)

- **Forms** lay their fields out in as many columns as fit, with notes and long text across the
  whole width; required fields carry a red asterisk; selects show a chevron and say "Select..."
  instead of "---------"; file fields look like buttons; Save and Cancel stay in reach at the
  bottom of a long form. A card that must stay one column adds `form-stack`.
- **Patient registration**: the three field sections in one column, the photo as a side panel.
- **Lists**: the table runs edge to edge in its card; search sits in the toolbar beside the
  filters and Export; the count, page size and page numbers share one footer; a whole row opens
  its record, and every list's Open link is the same (`HMS.openLink`).
- **Home pages**: rows of tiles and panels widen their last cards to fill the row, so the
  dashboard's nine tiles no longer leave one alone; tiles are more compact.

## Phases 23 and 24: security, audit, quality, deployment (2026-12-19)

### Phase 23 — security, audit and quality

- **Audit trail** (new app `audit`): who changed what, before and after, from which address and
  page, for every model of the system's own; records opened (patients, consultations) and
  downloads (reports, list CSVs). Administration → Audit trail, with a page per change and
  **Put it back** for a deleted row. Passwords and keys show only that they changed.
- **Sign-in limits**: eight wrong passwords for an address or forty from one place in fifteen
  minutes; blocked tries are logged as such.
- **Idle sign-out** after `SESSION_IDLE_MINUTES` (30).
- **Headers**: Content-Security-Policy (or report-only), Referrer-Policy, Permissions-Policy.
- **Uploads**: every file field checks what is really inside, the size, and an optional virus
  scanner (ClamAV over its socket). Consultation attachments now go under the hospital's folder.
- **Files are served through a checking view** at `/media/`, in development and production;
  until now production had no media route, and development served anybody's file to anybody.
- **Isolation sweep**: every page and every CSV download, opened by another hospital's admin;
  every Celery task must go one hospital at a time, and `each_hospital` now runs each inside its
  hospital.
- `tenant_export` and `tenant_purge`; `backup_db` with a rota and `restore_drill`.
- Coverage settings (70% floor), factory-boy factories, a GitHub Actions workflow on PostgreSQL.
- **Encrypted fields** (`apps/core/crypto.py`, with the `cryptography` package): national IDs of
  patients, staff, blood donors and whoever collects a body; patients' passport numbers; staff bank
  account numbers, on their records and payslips; the SMS and email gateway password, the payment
  gateway key and webhook signing secrets. The database holds `fernet:` tokens; the app reads the
  text. A patient's national ID keeps a keyed fingerprint beside it, so the search, the patient
  picker and the duplicate check still find a whole number. Keys rotate (`rotate_field_keys`); the
  migrations encrypt what was already there. The audit trail shows only that such a value changed.

### Phase 24 — deployment and documentation

- `Dockerfile`, `docker-compose.yml` (db, redis, web, worker, beat, backup, Caddy, optional
  ClamAV), `deploy/` with nginx, Caddy, systemd units and a nightly backup timer, logrotate,
  gunicorn settings, `deploy/deploy.sh` (zero-downtime reload), `.env.production.example`.
- Custom domains: a host check that accepts verified domains, and the endpoint Caddy asks before
  fetching a certificate on demand.
- `seed_demo --tenants 3`: furnished demo hospitals with their own palettes and logos.
- `docs/DEPLOY.md`, `docs/USER_GUIDE.md`, `docs/TENANT_ONBOARDING.md`.

### Left short

- Insurance policy numbers are not encrypted: they are part of a rule that one patient has a policy
  number once, which encrypted text cannot keep.
- A national ID is found by the whole number only; a part of one no longer finds anybody.
- The policy still allows inline scripts and styles (`'unsafe-inline'`), and the CDN files are
  not kept here yet.
- The audit trail does not see `QuerySet.update()` or `bulk_create`.
- A file is handed to anybody signed in to its hospital, not checked against their role: its
  name is random and unguessable, but a link passed along inside the hospital works.
- The restore drill fully restores SQLite; on PostgreSQL it needs an empty database to restore into.

## Plans of their own, check-in and the books (2026-12-19)

### P1 — Inventory, HR and payroll, and Accounts as plans

- Three more plans, each one part alone. Sign-up for a business that sees no patients says so.
- The report centre shows only the reports of the plan's modules: it showed every clinical report
  to a medicine shop until now.

### P2 — check in and check out

- A **Check in** card on the dashboard and on **My attendance and pay**, for anybody whose sign-in
  is a staff record. A press is a clock time like the machine's and makes the day the same way,
  night shifts too; a second press within a minute is the same press, and a month whose pay is
  worked out cannot be changed from here.
- **In now** on HR today. **My attendance and pay** is in everybody's menu when the plan has HR.

### P3 — Accounts

- New app `accounting`: a chart of accounts, journal entries that always balance, expenses and
  other income, money moved between accounts and by the owner, entries by hand.
- Every money and stock document posts by itself, and again whenever it changes; a posting that
  fails is logged and never stops the hospital's own work. `rebuild_books` and the **Make the
  books afresh** button make the books from the documents.
- Five reports under **The books**: trial balance, profit and loss, balance sheet, cash and bank,
  where the money went. The Accountant role keeps the books.

### Left short

- Cash flow is shown as cash and bank in and out by account, not as a statement by activity.
- Stock is posted at its batch's cost a day at a time, not move by move.
- The books are kept for the whole business; a branch does not narrow them.

## MediPOS M5 and M6: the till without internet, shop reports, and moving a shop across (2026-12-19)

### M5 — the till without internet

- The till keeps a copy of its store's shelves and its own page on the computer, so it opens,
  searches and sells with the line down. Sales wait on the computer, with a slip to print, and go
  by themselves when the line is back: into the seller's open register, at the time they were sold.
- Each basket carries its own id: pressing Pay twice, or a sale sent again, is one sale.
- A refused sale (a price moved, the stock went) waits with the reason, to be put back in the
  basket or removed. The register page warns before closing while sales are still waiting.

### M6 — shop reports and moving a MediPOS shop across

- Nine shop reports: the shop day by day with its profit, how customers paid, profit on each
  bill, sales by who sold them, cash registers, what customers owe, what the shop owes suppliers,
  what came in from suppliers, and stock by kind of medicine.
- `manage.py import_medipos` brings one MediPOS pharmacy's medicines, stock, suppliers, customers
  and dues across from its `dumpdata`, matching what is already here, with `--dry-run`.
- A customer can start with what they already owed (`opening_due`).

### Fixed

- A stock count's lines were unique without the business in the rule.

## MediPOS M3 and M4, and a new waiting hall board (2026-12-19)

### The waiting hall board

- Redesigned for a screen on the wall: the token being served large, with the doctor and room,
  the ones called just before, and who is next. A new token flashes and chimes (the sound can be
  turned off), the clock runs, the numbers are Bangla in Bangla, and a lost connection says so.

### M3 — customers, dues, offers

- **Customers**, a patient or not: credit limit, usual discount (no reason needed at the till),
  loyalty points, and an account with a statement. Dues are taken into the open register and
  show on the X and Z reports and the day book.
- The till picks a customer by name or phone, leaves part of the bill **on account** within the
  limit, and takes part in points. A return comes off the account first, then points, then cash.
- **Promotions** come off by themselves and need no reason; more than the promotion still does.
- **Quotations** (F8) print with a barcode; scanned at the till they ring up once, and not after
  they run out.
- The till can text the bill as a signed link that opens without signing in. With no SMS gateway
  set up the message is kept and marked not sent.
- **Till settings** per store: VAT, rounding and points.

### M4 — shelf work

- **Running out** shows the rate of sale, days left and a suggested order, which "Draft an order"
  uses.
- **Expiry**: write off expired batches, or send them back to their suppliers; **Written off**
  reports it at cost.
- **Stock counts**: a sheet to count on, kept as you go, posted as only the difference, with the
  value found and missing.
- **Stock requests** between stores: answered with a transfer, refused with a reason, or
  withdrawn.

## MediPOS M1 and M2, and Bangla (2026-12-19)

### English and Bangla

- Every page, menu, message and calendar is in English or Bangla, chosen in the top bar and kept
  on the person's account; a hospital picks the language new staff start in.
- Error pages (400, 403, 404, 500) were blank because they filled a block the layout does not
  have. They show again, and a page outside the plan says so.
- The Bangla is machine-written and wants a native speaker's read before a hospital sees it.

### M1 — plans decide what is there

- A plan's modules now hide the menus, pages, dashboard tiles, reports and permissions it lacks.
  A hospital with no plan keeps everything.
- A **Pharmacy** plan for medicine shops (৳1,500 a month, a placeholder), with a shop sign-up. A
  shop's counter has a customer name instead of a patient, and its set-up makes no wards, theatre,
  lab or payroll records.
- **Medicine catalogue**: DGDA's register, 41,197 medicines, searched by every word, ticked into
  the hospital's own list. Medicines have pieces in a strip and an MRP.
- **Barcode labels** with price, rack and barcode; a medicine with no barcode gets `MED000123`,
  which the counters scan.
- Payroll no longer stops with "Add a branch first." when the hospital has no branch yet.
- Six pages lit the wrong menu entry; each lights its own now.

### M2 — the till and the cash register

- **Till**: full-screen, scan or search, best sellers, piece, strip or box, first to expire or a
  chosen batch, a discount per line and on the sale, VAT and rounding set per store, payment in
  parts with the change, baskets put aside and taken back, the prescription box for controlled
  drugs, keyboard shortcuts, and 58 mm, 80 mm and A4 receipts. The till prices the basket the
  same way the server does, and the server refuses a sale whose total moved meanwhile.
- **Cash register**: open with a float, X report at any time, close by counting the drawer and
  print the Z report. It is the billing shift, so a person who also takes bill payments counts
  one drawer. The day book and the shift count a split payment under each of its ways.
- Not done: M3–M6 (customers and dues, shelf work, the till without internet, shop reports and
  moving a MediPOS shop across).

## The menu and the calendar, after MediPOS (2026-12-19)

- The sidebar is grouped under headings, with an icon for each section, and each section folds
  its pages open underneath. Only the section you are in starts open, so the list is short.
  The filter box opens the sections whose pages match; narrowed to icons, pressing a section
  widens the sidebar again.
- Ctrl K finds pages by name too.
- Date, month and time fields have a calendar in the hospital's colours, showing "12 Jan 2027",
  with Today and Clear. Nothing the forms send has changed.
- "Book an appointment" is now the page highlighted in the menu when booking.
- Not done: a script that fills a date field by itself does not update what the calendar
  shows. None does today, apart from the booking page, which sets the day before the calendar
  starts.

## Phase 22 -- REST API (2026-12-19)

### Keys and sign-in (`apps.api`)

- **The key or token decides the hospital.** No call names one, and another hospital's record is a
  404. Being signed in to the website counts for nothing.
- Keys for other systems, shown once and kept only as a digest, each with the scopes it needs, a
  last day if wanted, and a switch. **Nobody can put on a key what they may not do themselves.**
- Staff sign in to apps for a 15-minute token and a refresh token that works once. Using one twice
  signs the app out. Signing out, a new password, a closed account or the hospital pressing **Sign
  out** work at once.
- 120 calls a minute for each key or person, and 600 for a hospital, so one greedy system cannot
  take the others' share. Signing in is limited like the website's.
- Locked hospitals are refused, read-only ones may only read, and only plans with the API get it.

### What it gives out

- Branches, departments, services, doctors and their free times; patients with allergies and
  conditions; appointments; signed notes, prescriptions, vitals and stays; tests and lab orders;
  issued bills and receipts; stock in the store and the pharmacy.
- Patients can be registered and changed, and appointments booked, moved and cancelled, **through
  the same services as the desk**, so the API refuses what the desk refuses. A possible duplicate
  is a question (409), which also makes a retried registration safe.
- Unsigned notes, unreleased results and draft bills are not given out.
- Paging, search, filters and `updated_since` for keeping a copy up to date. Errors come in one
  shape with a code that does not change.
- The description at `/api/docs/` and `/api/schema/`, built from the code. `docs/API.md` explains
  what it cannot.

### Webhooks

- Nine events, written down with the work so that nothing undone is told, signed with HMAC, sent
  within a minute and retried for about a day and a half. An address that answers nothing for three
  days is switched off and the administrators told.
- **No message says anything about the patient**: it gives a link to read with a key.

### Not done

- Tried only against a stand-in receiver, never a real one.
- Webhook secrets are kept as they are, not encrypted, until Phase 23.
- No calls from web pages on other sites (CORS), by design for now.
- Nothing for imaging, theatre, the blood bank or HR; and the API changes only patients and
  appointments.
- The plans on sale in the dev database do not include the API, except Group. Alpha has it switched
  on by hand.

## Phases 20 & 21 -- Reports, messages and the patient portal (2026-12-17)

### Reports (`apps.reports`)

- Twenty-one reports: visits, doctors, diagnoses, new patients, beds and length of stay, emergency,
  turnaround of tests and scans, income by day, department, charge and doctor, discounts, debts,
  claims, medicine sales, margins, stock, expiry and attendance.
- One table is behind the screen, the print, the Excel file, the CSV and the email, so no two of
  them can disagree. Money comes from the same sums as the billing pages.
- **Each report has its own permission.** HR does not see the takings, nor the accountant the
  attendance.
- Reports by email, daily, weekly or monthly, always for whole days. Who may see one is asked
  again each time it goes.
- Every dashboard shows what that role may see, with charts in the hospital's own colours and a
  table behind each chart.

### Messages (`apps.notifications`)

- Bookings, changes, reminders, reports ready, admission, going home, unpaid bills and birthdays,
  by SMS, WhatsApp and email, each in words the hospital can change or switch off.
- Each hospital's own account: an SMS company's web address, Twilio, or a mail server.
- **Everything is written down, including what did not go and why.** A gateway that is down is
  tried three more times. One that may have taken the message is not asked again.
- No message says what is in a report.
- The bell tells staff about critical results, approvals, leave, low stock and online payments.

### Patient portal (`apps.portal`)

- Patients make an account, book and cancel, read their reports and prescriptions, see bills and
  receipts, put their address right, and look after their children's records until they are 18.
- **A patient is not a user of the system**, so no staff page can ever open for one.
- **Knowing the phone number is not enough to see a record**, because families share one. It takes
  the patient number and date of birth too, or a code from the desk.
- A report with a critical result asks them to ring instead of showing it.
- Paying by SSLCommerz or Stripe. **Coming back from their page proves nothing**: the company is
  asked, from our side, and a payment makes one receipt however often it is reported. A wrong
  amount, another currency or a warning from the company is held for somebody to look at.

### Changed

- Appointment reminders go through the hospital's own account. With none set up they are marked
  as not sent; before, they were marked as sent though nothing was.
- A receipt can belong to no counter, for money that came online. It is left out of every drawer.

### What testing it found

- A wrong password or code in the portal showed no reason at all.
- With sign-up closed, a code from the desk was useless: there was no way to make the account to
  use it in.
- Staff were never told of an online payment. The mistake was only logged, so the tests now stop
  on one like it.
- Printed sheets ran off the side of a phone.
- The production settings could not load: a name they used for Redis had never been defined.

### Not done

- **No real SMS, WhatsApp, SSLCommerz or Stripe account has been used.** They are written from
  the companies' instructions and tested against stand-ins. Try each on its test system first.
- Account passwords and keys are never shown again. Gateway passwords and keys are encrypted in the
  database since Phase 23.
- PDF means printing to PDF from the browser, for reports and for patients' papers. Reports by
  email go as Excel or CSV.
- A bill is paid online in full. A refund is recorded here and sent from the company's own site.
- Whether an SMS reached the phone is not known, only that the company took it.


## Phases 18 & 19 -- Blood bank, ambulance, HR and payroll (2026-12-17)

### Blood bank (`apps.bloodbank`)

- Donors, camps and donations. Somebody who is too young, too light, short of iron, or gave
  too recently is turned away with the reason.
- **Nothing is on the shelf until the tests are back.** One reactive result throws away every
  unit made from that bag and stops the donor for good.
- Stock by component and group, with dates, a least-to-keep for each, and who could be called
  when one runs short.
- **Red cells go out only after the patient's group is tested on this sample and a unit is
  cross-matched.** If the group is not what their record says, everything stops until somebody
  finds out whose sample it was. An emergency can have O negative, with the reason written down.
- Blood brought back goes on the shelf again only if it stayed cold and was out for under half
  an hour. A reaction is reported against the unit it came from.

### Ambulance (`apps.ambulance`)

- A booking checks that the vehicle is free. Sending one checks that it is on the road, and
  that the driver is in and has a licence that has not run out.
- The charge is worked out from the odometer and the waiting time. Another figure needs a reason.
- Fuel, repairs, services due, papers running out, and what each vehicle costs by the month.
- The emergency board's arrival form fills itself in from the trip.

### HR (`apps.hrm`)

- Staff records with contracts and papers, kept apart from sign-ins: a cleaner has a salary and
  no password. Recording a last day closes the sign-in the day after.
- **Attendance from the machine's own CSV log, or by hand.** A night shift that ends in the
  morning counts for the evening it began. Reading the same log twice changes nothing, and a day
  somebody corrected is not written over.
- **Absence is worked out, not typed**: due in, no clock time, no leave, no holiday. The
  register and the payroll read the same sheet.
- Leave is asked for, then approved by HR or whoever they report to, never by themselves. A
  doctor's leave closes their clinic for those days, and says how many patients are booked.
- Everybody has a **My leave and pay** page under their name: balances, their month, payslips.

### Payroll (`apps.hrm`)

- Salary structures, raises from a date, overtime, loans and advances. A raise or a joining in
  the middle of a month counts from its day.
- A run can be worked out again as often as needed until it is approved. **Approving it fixes
  the figures and closes that month's attendance.** Nobody's pay goes below nought for a loan.
- HR makes it up, an administrator approves it, the accountant pays it. There is a file for the
  bank, a salary sheet to sign, and a payslip to print.

### Changed

- Blood and ambulance trips come to the billing desk, or go on the stay's bill, by themselves.
- New roles: **Blood Bank Officer** and **Ambulance Coordinator**. HR has real powers now.

### What walking the site found

- The blood slip and the bag labels printed the barcode's code instead of the bars.
- The button from a finished trip to the emergency board was broken.
- A trip whose patient was only named after their stay was billed would have been on no bill.
- The file for the bank was a CSV with a mark in front of each account number, which a bank would
  have refused. It is now a spreadsheet that keeps the number as it is.
- Six more links led people to a page they may not open, most of them from earlier phases.

### Not done

- **No attendance machine is connected.** Its log is exported and uploaded. The machines differ
  by maker, so a live link needs one to test against.
- Income tax is not worked out. Put what each person owes on their payslip by hand.
- A payslip is a page to print or save as PDF from the browser, not a PDF file by itself.
- Salaries and loans are recorded as paid, not sent, and there is no general ledger for them.
- There is no tracking of ambulances on a map.
- The optional parts of Phase 18 were left out: diet and kitchen, laundry, complaints and
  gate passes.

## Phases 16 & 17 -- Store, assets and patient billing (2026-12-17)

### Store (`apps.inventory`)

- A ward asks, somebody else approves, the store hands over, in as many goes as it takes.
  Nobody approves their own request. What is not coming is closed with a reason.
- Every change is a line in a ledger that adds up to the shelf, at a moving average cost.
- **A stock count hides what the book says until a figure is typed.** Closing it corrects
  the shelf by the difference found, so what went out meanwhile is not counted twice.
- Use by department, minimum levels, deliveries (the same challan is refused twice),
  transfers, and barcode labels.

### Assets (`apps.inventory`)

- The register works out what each thing is worth on any day: evenly, by a share each year,
  or not at all. Getting rid of one shows the gain or the loss.
- Faults, services and calibrations. A machine stays out of use until every fault that
  stopped it is mended. Warranties, contracts and services due show up before they lapse.

### Patient billing (`apps.billing`)

- **Clinic, emergency, laboratory, imaging, operations, pharmacy and ward all come to one
  bill.** Departments do not write to it: the desk gathers what has been done and not
  billed, so nothing is billed twice and what is missed stays on a list.
- A draft can be changed; **an issued bill only by a credit note**. Cancelling one puts its
  charges back on the list.
- Discounts have a reason, a ceiling and, over it, an approval. Packages cover what they
  say, up to a number or an amount. Tax is worked out after discount, included or added.
- Split payments, deposits that go on a stay's bill by themselves, and refunds in three
  steps: asked, approved by somebody else, paid from an open drawer.
- **A counter is opened, counted and closed.** What it should hold includes the pharmacy
  till of the same person. A difference needs a reason, and a second person checks it.
- Insurers and employers: co-pay and limit from the policy, pre-authorisation, sending,
  questions, one payment across many claims, and what they will not pay goes back to the
  patient or is written off.
- Doctors' commission on what they did, sent or saw, after discount. It can be paid out only
  once the bill is paid, and goes back with a credit note.
- Daily collection, debts by age with promises to pay, and a statement for each patient.
- New role: **Cashier**. It cannot approve a discount, cancel, credit or write off.

### Changed

- Paying a ward bill in full clears the patient to leave. "Let them go owing" leaves a debt
  on the books.
- Medicines can be sold on account to a registered patient. They are billed at the desk and
  stay out of the till.
- What the hospital pays for this software is now under `subscription:` addresses in the
  code. `billing:` is what patients pay.

### What walking the site found

- A deposit was not taken off the suggested payment, so a cashier who accepted the figure on
  the screen was refused.
- A claim that was prepared and never sent appeared nowhere. The billing desk now counts them.
- The store's front page never counted past 12.
- The bill's remove button showed on ward charges, which only the ward can strike out.
- Nurses and the theatre manager may report a broken machine, but the form was on a page they
  cannot open. It is now on **Repairs** as well.
- About twenty links, most of them older than these phases, led people to a page they may not
  open. They were found by following every link as each role.

### Not done

- **Payments are written down, not collected.** No card or bKash gateway is connected.
- Eligibility is what the policy on file says. No insurer is asked over the internet, and a
  claim is printed, not sent.
- Dues are followed up by hand: no SMS or email reminder.
- A stay closed before this phase has no bill in the accounts. It keeps its ward bill.
- There is no general ledger. Reports across the whole hospital are Phase 20.
- Blood bank and ambulance charges arrive with Phase 18.

## Phases 14 & 15 -- Theatre, emergency and pharmacy (2026-12-17)

### Emergency (`apps.emergency`)

- **Nobody needs a name to be treated.** What is wrong and male or female is enough; an
  unknown person gets a real record marked "details incomplete" until the form is filled.
- Triage is ESI 1 to 5 and is a history: moving somebody up or down asks what changed.
  The board puts the untriaged first, then the sickest, and marks whoever has waited too
  long.
- **A medico-legal patient does not leave before the case is written.** Once signed the
  medical part locks; the police part stays open, because the police come later.
- Admitting from the board opens the ordinary admission form and closes the visit with it.

### Operation theatre (`apps.theatre`)

- A booking checks the theatre (with its cleaning time), the surgeon, the team and the
  patient. An operation asked for in emergency shows on the ward file once they are in.
- **The safety pauses come in order**: ward checks, sign in, time out, sign out. An
  emergency may skip the ward checks and nothing else. No consent, no sign in.
- What is used comes off the theatre store's shelf, batch by batch. A package price covers
  sutures and never an implant, which also needs its serial number.
- Signing the note locks it and puts the orders on the ward file.

### Pharmacy (`apps.pharmacy`)

- **The first to expire is sold first, and expired stock cannot be sold.** Every change in
  stock is a line in a ledger that always adds up to what the shelf says.
- The counter takes a scanner, a prescription, or a patient in a bed. The total on the
  screen is sent back, and the sale is refused if the price has changed since.
- A recorded allergy stops a sale until somebody writes what the doctor said. Controlled
  drugs need a name and a prescriber, and have their own register.
- Orders, part deliveries, free packs, supplier bills, payments and returns; transfers
  between stores belong to nobody until they are received.
- Day book and margins, at what each batch actually cost.
- A pharmacist cannot approve a discount or pay a supplier. Two new roles can: Pharmacy
  Manager, and Theatre Manager for the diary.

### What walking the site found

- **A name already used crashed every master list with an error page**, since Phase 3. The
  rule includes the hospital, which no form shows, so Django skipped it and the database
  refused the row. It is now a message, in every form that has such a rule.
- **The dashboard's chart was invented**: seven bars typed into the page. "Sign-ins (7
  days)" counted every sign-in ever, and all roles could see who signed in and when. The
  figures are now real and only for whoever manages staff; others get their own work.
- The "Active" tick box sat on top of its own label in every master form.
- Dates came out as "Dec. 17, 2026, 2:24 p.m." wherever a template did not say otherwise.
- Scanning a box already on a prescription started a second line instead of adding to it.
- Reception was offered a triage level that was then thrown away.
- The menu had no way for a pharmacist to reach medicines or suppliers.
- The accountant was offered as an anaesthetist.

### Not done

- Emergency and outpatient fees are not charged: there is no outpatient bill until Phase 17.
- The diary is drawn by us, not by FullCalendar's timeline, which is a paid add-on. An
  operation is moved on its form, not by dragging.
- Ambulances are a number on the visit; the fleet is Phase 18.
- The day book is what the drawer should hold. Nobody counts it against that yet.
- Pharmacy sales are not in the accounts until Phase 17.

## Phases 12 & 13 -- Imaging and inpatients (2026-12-17)

### Imaging (`apps.radiology`)

- Modalities, machines, procedures and report templates are master lists. A study goes
  ordered, booked, on the machine, taken, reported.
- **Pregnancy is asked before the machine starts**, not noted afterwards. Going ahead
  with a yes needs who decided, and why.
- **A signed report is never edited.** Corrections are addenda that print underneath it.
  A finding that cannot wait asks who was told.
- Pictures, DICOM and PDF are stored by what the bytes are, not by the file's name, and
  served only to somebody allowed to see the study.
- The printed report carries a QR check that shows initials and a date, never a finding.

### Inpatients (`apps.ipd`)

- **A bed holds one person.** The bed is locked while it is given out, and a transfer
  closes one stay and opens the next at the same instant.
- **One bed charge for each midnight**, at the rate of the bed they were in then.
  `post_ipd_charges` is safe to run twice, and closing a bill catches up anything missed.
- **The medicine chart is worked out from the orders.** A dose is struck out, never
  deleted. Orders are checked against recorded allergies, by name only.
- **Leaving is five steps held by different people:** the doctor signs and orders the
  discharge, billing closes and clears, the desk issues the gate pass and the bed goes
  to be cleaned.
- A death stops every medicine, marks the patient and orders the discharge.

### What walking the site as six different roles found

- **Anything typed into a name ran as a script in every list.** DataTables writes cells
  as HTML and nothing escaped them, so a patient registered as `<img onerror=...>` at
  reception executed in the browser of any administrator who opened the list. Cells are
  now escaped in `apps/core/datatables.py`, which every list goes through.
- **No message on the site had ever been visible.** Bootstrap hides `.toast` unless its
  own script shows it. Every "Saved" and every refusal since Phase 2 was in the page and
  on nobody's screen, while the tests that looked for the words passed.
- **Every list showed times in raw UTC**, six hours out, and the CSV exports did too,
  with a Python dict where the status should be. Search results and the dates in a draft
  discharge summary had the same fault. A test now bars formatting a stored time raw.
- Wide lists ran off the edge of their card; the sidebar never marked the current page.
- Merging two patients left behind what later phases had added. A test now fails when a
  new model points at a patient and the merge does not know about it.
- The draft discharge summary called a result with no reference range "normal".
- After a death the discharge steps claimed a summary had been signed.

### Not done

- No DICOM viewer: DICOM files are kept and downloaded, not displayed.
- Clearing a bill records that it is settled. Taking the money is Phase 17.
- Allergy matching is by name; it does not know drug classes, doses or interactions.
- Nothing runs `post_ipd_charges` by itself until a scheduler is set up.

## Phases 10 & 11 -- Consultation, prescriptions and the laboratory (2026-12-17)

### Consultation and EMR (`apps.emr`)

- **A note is signed, then amended, never rewritten.** Amending reopens it with a
  reason; signing again marks it "amended" for good.
- **A prescription line stores what was written.** Renaming or retiring a medicine in
  the catalogue does not change what a patient was handed. Certificates copy the
  doctor's name, qualifications and registration for the same reason.
- **A diagnosis is a row, coded where a code fits.** Free text is allowed; only coded
  ones can be counted.
- **Vitals are their own record**, so a nurse takes them without touching the note.
  BMI is computed, and banded by the WHO Asian cut-offs (23 and 27.5, not 25 and 30).
- **Favourites count themselves** from what a doctor prescribes. Choosing a medicine
  fills in its usual directions, never over something already typed.
- Signing books the follow-up the doctor wrote down, walk-ins included. A full clinic
  never stops a note being signed.
- `Medicine` lives in `apps.masters`, so doctors and the Phase 15 pharmacy share a list.

### Laboratory (`apps.lab`)

- **Enter, verify, release: three acts, two people.** Technicians enter. The new
  Pathologist role verifies, releases, and corrects a released result. Nobody outside
  the laboratory sees a number, or a hint of one, before release.
- **The narrowest reference range wins** by sex and age, and is copied onto the result,
  so an old report keeps the range it was judged against.
- Changing a verified value undoes the verification. Rejecting a sample discards what
  was read from it. Nothing can be entered before a sample is collected.
- A critical value asks at once who was telephoned, before verification.
- Turnaround runs from collection, not from ordering.
- Tube labels carry a real Code 128 barcode, and report QR codes are drawn locally. The
  public check shows initials and a date, never a result.

### What walking the site and re-reading the code found after the suite was green

- **A medicine could be saved with another one's dose.** An empty `<select>` posts
  nothing, so a hand-written line shifted every later row up by one. The test for this
  screen posted tidier data than a browser does. The page now always posts every
  column, and the server refuses rows of unequal length instead of guessing.
- **`static/css/base.css` was never loaded by any page.** Rounded corners had been
  missing for as long as they had been specified and printed sheets followed dark mode. The test meant to catch
  this read the folder; it now reads a rendered page. The file is gone.
- **Existing hospitals' doctors, nurses and receptionists had no access to Phases
  8-11.** `sync_roles` refreshes only Hospital Admin. Use `--standard-roles`.
- The patient's name scrolled under the top bar on the consultation screen.

### Not built, or built short of the plan

- **Reports, prescriptions and certificates print from the browser** ("Save as PDF"
  works). There is no server-made PDF and no digital signature; the QR code is the
  authenticity check. A PDF library would have to be installed.
- **Calculated parameters are not calculated.** The model has a formula column but
  nothing evaluates it, so the form does not offer it.
- **Nothing is billed yet.** Prices are copied onto order lines for Phase 17.
- Radiology requests are recorded on the note; there is no department to send them to
  until Phase 12.
- The barcode is checked by decoding its bars in a test, not with a physical scanner.

## Phases 8 & 9 -- Doctors, rotas, booking and the OPD queue (2026-12-17)

### Doctors and staff (`apps.staff`)

A doctor is a staff `User` with a clinical profile hanging off it, not a second kind
of person. Sign-in, roles and the audit trail all live on `accounts.User`, and a
doctor who was not one would be a parallel account to keep in step forever.

- **The fee lives on the doctor.** Phase 6's rule is that a service price has exactly
  one home, the price list. A consultation fee is not a service price: two
  consultants holding the same clinic in the same room charge differently, and the
  difference is about the person. So `consultation_fee`, `followup_fee` and
  `emergency_fee` are columns on `Doctor`, and a test asserts they stay there.
- **Availability is a weekly pattern, not stored slots.** A row says "Tuesdays, 17:00
  to 20:00, at this branch"; the slots are computed from it on the day. Storing a
  year of slot rows would mean a migration every time a doctor moved their clinic.
- **Leave is a fact about a day, or about an hour of one.** Whole-day absence is the
  common case, but an afternoon in theatre must close the afternoon and leave the
  evening clinic standing -- so `starts_at`/`ends_at` are optional, and the slot
  engine subtracts only the hours given.
- **Commission rules** are per doctor, per basis (consultation, service, referral,
  admission), flat or percentage, with their own validity dates. The real
  arrangements in a private hospital are not one number.
- **The rota points at a `User`, not a `Doctor`**, so nurses, technicians and porters
  are on it. A duty roster that could not include its nurses would be of little use.
  It is written a fortnight at a time through a date-range form, capped at a quarter.
- **Specialities register through Phase 6's master-data registry** from inside
  `apps.staff` -- the proof that the registry is genuinely extensible by another app
  rather than a closed list.

The plan's "public profile for the portal" ships as a **signed-in** doctor directory.
Host-based tenant resolution does not exist yet: `TenantMiddleware` resolves the
hospital from the signed-in user, and `TenantDomain` has nothing resolving by host.
A truly public page would have no way to know whose doctors to show. It arrives with
the patient portal in Phase 22.

### Appointments and the OPD queue (`apps.appointments`)

- **The slot engine refuses, and says why.** Full, past, no clinic at that hour, the
  doctor is away -- each is a different message a receptionist can act on, not a
  generic rejection.
- **The booking form does not trust the time it is handed.** It validates the
  patient, doctor and branch and then passes the time to `services.book()`, which
  re-checks it against the engine behind a row lock. A form that accepted any
  datetime would be a way to drop an appointment into a lunch break.
- **The double-booking race is real and is locked.** Two receptionists on the last
  free slot both count one taken, both see room, both save. `book()` takes
  `select_for_update()` over the doctor's rows for that day before counting anything.
- **The queue is a status on the appointment, not a second table.** Booked, confirmed,
  checked in, called, in consultation, completed, cancelled, did not attend. One row
  means the queue can never disagree with the appointment it came from.
- **Tokens restart daily, per doctor, per branch.** Token 148 on a Tuesday morning
  would mean nothing to the person holding the slip. Allocation is under the same
  kind of lock as booking: two arrivals at once must not be handed the same number.
- **A no-show does not free the slot.** The doctor sat through it. Reselling the hour
  afterwards would be a fiction in every report built on top of it.
- **Reminders are recorded whether or not they are sent.** Which SMS gateway a
  Bangladeshi hospital uses is one of the five questions still unanswered, and
  guessing means an integration to tear out. `REMINDER_BACKEND` names the sender; the
  default records. The rows exist either way, because "was the patient actually
  told?" is a question only a record can answer.
- **A reminder whose moment has gone is never queued.** Booked this afternoon for
  tomorrow morning: the "day before" reminder would fire instantly. It is dropped.
- **The hall board shows a token and a first name.** Not the MRN, not the reason for
  the visit. It hangs on a wall and the whole room can read it. A test asserts the
  feed never carries the reason or the MRN.

FullCalendar's resource-timeline view -- a column per doctor -- is a paid plugin.
Rather than ship something that needs a licence, the calendar filters by doctor in
the free time grid, and the per-doctor view is a slot-by-slot day list at
`appointments:doctor_day`. Drag-to-reschedule posts to the same `services.reschedule()`
the buttons use; a refusal reverts the drag and says why, because a silent snap-back
leaves the user with no idea what happened.

### What walking the running site found that 1,089 tests did not

1. **Every `page_actions` block in the application was dead.** The page header lived
   in `{% include "partials/_page_head.html" %}`, and a `{% block %}` inside an
   include belongs to the included template, not to the inheritance chain -- so every
   page's Add, Export, Register and Book button rendered nothing, on every screen,
   for as long as the base template had existed. No test caught it because no test
   asked whether a button was on a page. The markup is now inline in
   `dashboard/base.html` and `platform/base.html`, and
   `test_no_block_is_defined_inside_an_included_template` fails the build if any
   included template ever defines a block again.
2. **The waiting-hall board rendered inside the staff dashboard**, sidebar and all --
   useless to the people reading it and a map of the hospital's admin screens shown
   to a roomful of strangers. It now extends the bare shell.
3. **The doctor's week grid was unreadable**, seven fixed columns in the profile's
   narrow left column giving each day about thirty pixels: "MONDAY" broke across two
   lines and the branch name across six. The grid is `auto-fit` now and the profile
   gives the week the wider column.

### Also

- `sync_roles` run again: every hospital's admin role gained the 36 permissions these
  two phases added. A hospital provisioned before a phase ships cannot otherwise
  reach anything that phase added.
- A new `HMS.toast(text, kind)` for things that happen without a page load.
- `DoctorForm` filters its user list under the tenant it was *handed* rather than the
  ambient one. `Doctor.objects` is fail-closed, so built outside a request it had
  been quietly excluding nobody.
- `send_appointment_reminders` is the cron entry point, with `--slug`, `--limit` and
  `--dry-run`.

## Phases 6 & 7 — Master data and the patient record (2026-12-17)

Phase 6 is everything a hospital has to describe before it can treat anyone; Phase 7 is
the patient. They shipped together because a patient needs a branch and a number before
they can exist, and a master list with nothing pointing at it proves nothing.

### Phase 6 — Master data (`apps/masters`)
- **Nineteen lists behind one registry.** `MasterSpec` names a model, its columns, its
  form fields and its import columns; the list, table feed, form, delete, import,
  template and export views are generic and read the spec. Adding a master list is one
  `register(...)` call, not six files. A guard test walks every spec and asserts its
  columns and form fields name real fields.
- **The estate is a chain**: branch → block → floor → ward → room → bed, each link
  `PROTECT`ed. It was `CASCADE` first; deleting one ward would have taken two dozen beds
  with it without a word, so the hierarchy now refuses and the screen says what is still
  inside.
- **There is exactly one place a price lives.** `BedType.service` is a required FK, so a
  bed charge flows through the same per-branch, date-effective `ServicePrice` list as a
  consultation does. A second `daily_rate` column was considered and rejected: a second
  place to put a price is a second price to disagree with the first.
- **Numbering that cannot collide.** `DocumentSeries.take()` locks the row with
  `select_for_update()` inside a transaction. Two receptionists registering at the same
  moment is the ordinary case, not the exotic one, and `next_number + 1` without a lock
  is exactly how two patients come to share an MRN. Per-branch or group-wide, with
  yearly/monthly resets and ten series seeded.
- **ICD-10 is global, not copied per hospital** — tens of thousands of rows times every
  customer, for a catalogue nobody edits. `manage.py import_icd10` loads a CSV (a 58-code
  Bangladesh-weighted starter set ships with the project) and is safe to re-run.
- Branch context lives in the session, resolved through the *scoped* manager, so a
  tampered `branch_id` pointing at another hospital resolves to nothing.
- Excel/CSV import is **all or nothing**: one bad row and nothing is written. A half-
  loaded price list is worse than no price list.
- `manage.py seed_masters <slug> [--demo]` furnishes a hospital; provisioning now calls
  `ensure_default_masters()` so a new hospital can register a patient immediately.

### Phase 7 — The patient record (`apps/patients`)
- **Age is a date of birth plus a flag.** Many people arriving at a hospital in
  Bangladesh do not know their date of birth, and a system that insists on one collects a
  thousand entries of 01/01/1980. Give an age and the record stores a derived date marked
  `dob_is_estimated`, so age arithmetic has one code path and the display says `~41 y`.
  Babies read in months, newborns in days, and a deceased patient stops ageing.
- **Duplicate detection warns, never acts.** Same national ID or same name-and-date is
  `certain`; a shared phone is only `likely`, because families share one. The registration
  form shows what it found and makes you say "none of those" before it saves.
- **Merging keeps everything.** The losing record is flagged and pointed at the winner
  rather than deleted, so an old MRN on a paper file still leads somewhere; blank fields
  on the keeper are filled but filled ones are never overwritten; and the merge is
  recorded with who, why and what moved.
- **The 360° timeline is a registry.** Visits, admissions, labs, prescriptions and bills
  are Phases 9–17, so the timeline cannot import them. Each later phase calls
  `register_source()` from its own app. A source that raises is skipped with a note — a
  broken pharmacy module must not stop a doctor reading an allergy list.
- Document vault, allergies with severity, long-term conditions linked to ICD-10, next of
  kin and insurance, each on the record page with its own small form.
- Webcam capture writes a data URL into a hidden field, decoded and size-checked
  server-side; the camera stream stops the moment a picture is taken.
- **The patient card's QR encodes the MRN and nothing else.** Cards get photographed and
  left on desks; a QR that reads out a name and phone number to anyone who scans it is a
  leak waiting to happen. Scanning follows a merge to the record that survived.

### What walking the running site found that 896 tests did not
The same lesson as last time, three more times over.
- **A hospital admin got a 403 on the patient list.** Roles are seeded at provisioning,
  so every hospital that existed before Phase 7 had an admin role that could not reach
  it. Fixed with `manage.py sync_roles`, now a deploy step, plus real permission sets for
  the eight non-admin roles (a receptionist can register a patient but not record an
  allergy). Seven tests cover it.
- **The first real merge returned a 500.** Two records of one person carry the *same*
  penicillin allergy — that is what makes them duplicates — and a bulk reattach walks
  straight into the per-patient uniqueness constraint. Rows now move one at a time, and
  one the keeper already has stays with the record being merged away. Nothing is deleted.
- **`--border`, `--radius-lg`, `--gap`, `--shadow` and `--primary-contrast` were never
  defined.** A `var(--typo)` is silent: a dozen borders and every card shadow were simply
  missing, and nothing looked broken enough for anyone to notice. A new test now walks
  every `var()` in the stylesheets and fails on one that nothing defines.
- Smaller things the screen showed and the tests could not: a registration timed at
  `00:00` that nobody had timed, `MRN MRN-000001`, and the hospital's name printed twice
  on a card with very little room on it.

## Phases 1, 4 & 5 — Subscriptions, the platform console, and the public site (2026-12-15)

Phase 1 was built first, as the foundation it had to be. Phase 4 is a console for plans,
subscriptions, invoices and access states; Phase 5 prices itself from `Plan` and claims
subdomains. There is nothing real to administer or sell without those models, so they
were built properly rather than stubbed.

### Phase 1 — Plans, subscriptions and the access gate (`apps/subscriptions`)
- **Access state is derived, never stored.** `compute_access_state()` decides it from
  lifecycle, trial end and paid-until; `annotate_access_state()` computes the same thing
  in SQL for list filtering. A thirteen-case matrix runs both and asserts they agree, so
  the two can never drift.
- Six states in three buckets: `trial`/`active`/`grace` work, `expired` is **read-only**,
  `suspended`/`pending` are locked. Expired hospitals keep read access on purpose —
  taking a patient's records away over a late invoice would be indefensible, and in
  places unlawful. Grace is fully usable.
- `Plan` is a global catalogue (exempt from tenancy, with a documented reason). Invoices,
  payments and subscription events are **tenant-owned**, which is the safer default and
  gives every hospital its own billing screen for free.
- `apps/subscriptions/services.py` is the single entry point for every commercial change.
  Each one writes a `SubscriptionEvent`, so the history is a record, not a reconstruction.
  Renewing early extends from the existing end date rather than from today.
- `SubscriptionGateMiddleware` enforces the buckets on every request. Platform staff pass
  through, because support must be able to see a suspended hospital.
- Usage counters resolve their models by label, so a counter for a phase that does not
  exist yet reports "not measured" rather than a confident zero.
- `manage.py seed_plans` ships four plans; `manage.py provision_tenant` now wraps the
  same `provision_hospital()` the console and self-serve signup use.

### Phase 4 — The platform console (`apps/platform`)
- The only app permitted to lift tenant scoping; a test still enforces that.
  `ConsoleBypassMixin` holds the bypass for the whole request **including template
  rendering**, which a `TemplateResponse` otherwise defers until after the view returns.
- Hospitals list with live state badges and an SQL state filter, CSV export, and full
  create / suspend / reactivate / change plan / extend / cancel actions.
- SaaS invoicing: per-hospital numbering, part payments, overpayment refused, void
  blocked once money has been taken, and settling an invoice extending access to the end
  of the period it covers.
- Dashboard: MRR, ARR, churn, receivables, signups and revenue by month, plan spread.
  **MRR counts only hospitals that are actually paying** — counting trials would be a
  dashboard that lies.
- **Impersonation ("view as")** is read-only, is refused on every unsafe method, shows a
  banner the whole time, is stopped only by POST, and writes an `ImpersonationSession`
  that the hospital itself can read. Support can look; support cannot touch.
- Announcements (global or targeted, scheduled), a support-ticket inbox with internal
  notes, per-hospital feature-flag overrides, usage against plan, and the signup queue.

### Phase 5 — Public website, signup and onboarding (`apps/public`)
- Marketing pages that price themselves from `Plan`; a private plan is never advertised.
- **The marketing site always wears the platform's own branding.** A visitor signed in to
  a hospital was seeing the vendor's homepage in that hospital's name, logo and colours,
  which both looks broken and tells anyone at a shared workstation whose session it was.
- Signup creates nothing but a `SignupRequest`. The hospital is built only after the
  email is verified — otherwise anyone could create a hospital in someone else's name
  and burn the address they wanted.
- Live subdomain availability, reserved words refused, and a suggestion offered when the
  address is taken between signing up and finishing.
- Onboarding: password (run through Django's validators), a palette, terms. On submit the
  hospital is provisioned, branded, given its roles, and the administrator is signed
  straight in — no second form, no second password.
- **A signup always starts a trial**, even when the visitor picked no plan and even on an
  install with no plan catalogue. Found by walking the real site: the hospital was built,
  branded and signed into, then locked on the first screen.

### Fixed along the way
- `invoice.balance` silently reported a fully-paid invoice as unpaid when read outside a
  tenant context, because the related manager is scoped. It now refuses to answer: for
  money, an error beats a wrong number.
- The subscription gate exempted the whole `accounts` namespace, so an expired hospital
  could still create staff. Narrowed to the sign-in, password and profile views by name.
- A nurse could see the hospital's invoices on the sidebar. Billing is permissioned now,
  and the gate sends people without that permission to the dashboard rather than to a
  403.
- A hospital with no trial and no paid period read as "expired" (and therefore readable).
  It now reads as "awaiting activation", and is locked.
- The console shell was written against `.sidebar` and `.topbar` while the stylesheet
  defines `.app-sidebar` and `.app-topbar`: everything rendered, nothing errored, and the
  navigation came out as pale grey on white. A new test now checks that every class a
  template uses has a rule somewhere, and it found four unstyled badge variants too.
- Two console pages returned 500 on a plain GET. A route sweep now opens every console,
  public and billing page, because posting to a view is not the same as looking at it.

### Numbers
- 633 tests pass. `black`, `isort`, `ruff` and `manage.py check` are clean.
- Still no literal colour in `static/css/` or any template, bar `#fff` on the print
  stylesheet and the danger button.

## Phases 2 & 3 — Accounts, dashboard shell, and the white-label theme engine (2026-12-15)

Built together in one pass: Phase 3's tokens had to exist before Phase 2's shell could
consume them, and both own `templates/base.html`, `static/css/` and `config/settings`.
Phase 1 (plans and the subscription gate) is still open — nothing here depends on it.

### Phase 3 — Branding & theme (white-label, per hospital)
- **10 built-in palettes live in code** (`apps/branding/presets.py`), not the database:
  version-controlled, no migration to adjust, identical for every hospital. A hospital
  clones one into a `ThemePreset` row it owns and edits freely. This keeps the tenancy
  guard airtight — no nullable-tenant model, no exemption.
- `SiteIdentity`, `ThemePreset` (39 tokens), `ThemeSetting`, all `TenantOwnedModel`.
- `resolve_branding()` — one entry point, cached per hospital, invalidated by signals.
  Precedence: the staff member's own choice (if allowed) → the hospital's palette →
  the shipped default.
- `{% theme_root_style %}` writes the tokens onto `:root`; `[data-theme="dark"]`
  overrides them. **No literal colour exists in `static/css/` or any template** — a test
  enforces it. Changing a palette restyles tables, Select2, FullCalendar, Chart.js and
  the print stylesheets at once.
- `{% site_logo %}` falls back variant → light → icon → a text wordmark, so a hospital
  that uploads nothing still looks finished.
- Contrast guard: WCAG AA checked on seven colour pairs before a palette goes live, with
  a suggested fix.
- Screens: Branding (identity, logos, letterhead, legal block), Appearance (live palette,
  mode, per-user override), Palette library (clone / activate / export / import JSON),
  and a palette editor with a live preview that repaints as you type.
- `manage.py build_theme_css` bakes a palette to a static file for CDN caching.

### Phase 2 — Accounts, roles and the dashboard shell
- `Role` (tenant-owned — `auth.Group` is global and two hospitals both need a "Doctor"),
  `StaffProfile`, `LoginActivity`, and `RolePermissionBackend` feeding `user.has_perm`.
- Auth: email sign-in, logout, password change, full password-reset chain, and sign-in
  recording — successes, failures, and attempts on addresses that match no user.
- Dashboard shell: collapsible searchable sidebar, topbar, breadcrumbs, toasts, account
  menu, light/dark/system switch, ⌘K command palette.
- **The reusable UI kit every later phase inherits**: `ServerSideDataTableView`
  (search, per-column filter, ordering, paging, CSV export of the filtered set),
  the generic Select2 AJAX endpoint with a registry, the command-palette provider
  registry, and the Chart.js theme bridge.
- Permission matrix: roles × permissions, grouped by module, saved in one POST.
- `manage.py provision_tenant` creates a hospital with branding, 9 standard roles and
  an administrator.

### Bugs found and fixed while building (each by a test or by looking at the screen)
1. **Cross-tenant data leak in the Select2 endpoint.** `User` is tenancy-exempt, so
   `User.objects.all()` is unscoped — the endpoint served one hospital's staff list to
   another. Now every Select2 source whose model carries a tenant is filtered by it, with
   a regression guard.
2. **`permission_required` on table endpoints was decorative.** `DashboardMixin` only
   checks sign-in and hospital, so every list endpoint was readable by any signed-in
   member of staff. Now enforced, with a guard that fails the build if a table view omits it.
3. **Django's auth views shadowed the branding context.** `LoginView` injects its own
   `site` from `django.contrib.sites`, and a view's context beats a context processor —
   so the hospital's logo and name vanished on the sign-in page. The variable is now
   `brand`, which cannot collide.
4. **Three shipped palettes failed WCAG AA** (sunset 3.56:1, midnight 2.14:1,
   emerald-care 3.77:1 for text on primary buttons). Caught by a test that checks every
   built-in. Emerald was deepened; sunset and midnight now use dark labels on their
   bright primaries.
5. **The contrast guard gave advice that did not work.** It only pushed a colour away
   from the background's brightness, so "fix white on orange" returned white. It now
   tries both directions and falls back to whichever of black/white is legible.
6. **A multi-line `{# #}` comment rendered to the page.** Django only supports those on
   one line. Fixed, plus a guard over every template.
7. **Sidebar tokens paired with the wrong background.** `--sidebar-active-text` is chosen
   to contrast with the active pill, but was also used for the brand text and hover state,
   which sit on `--sidebar-bg` — unreadable on several palettes.
8. **Theme mode was stored per browser, not per user.** On a shared ward workstation the
   previous person's light/dark choice applied to whoever signed in next.
9. Deep links 403'd anonymous visitors instead of sending them to sign in with `?next=`.
10. `upload_to` as a closure could not be serialised into a migration; it is now a
    deconstructible class.

### Verified
- 278 tests pass; `ruff`, `black`, `isort` and `manage.py check` clean.
- Two hospitals provisioned and driven in a browser: Alpha (teal → switched live to
  Sunset) and Beta (indigo, unaffected). Dashboard, appearance editor, palette library,
  account menu, dark mode and the themed Chart.js all confirmed on screen.

### Known gaps, deliberately left
- Vendor assets (Bootstrap, jQuery, DataTables, Select2, FullCalendar, Chart.js) load
  from a CDN. Hospitals often have poor connectivity, so these should be vendored
  locally before deployment — it needs downloading files, which is your call to approve.
- `LoginActivity` is tenancy-exempt by necessity (it records platform staff and unmatched
  addresses). Views must call `LoginActivity.for_tenant()`; Phase 23's audit trail
  supersedes it.
- The dashboard's weekly chart uses placeholder figures until real clinical data exists.

## Phase 0 — Foundation & tenancy core (2026-12-15)

**Project scaffold**
- Split settings (`base` / `dev` / `prod` / `test`), `django-environ`, `.env.example`.
- One `DATABASE_URL` drives SQLite in dev and PostgreSQL or MySQL in production — the
  database choice is still open and no longer blocks anything.
- Rotating file + console logging, `ATOMIC_REQUESTS`, session hardening, WhiteNoise.
- `black` / `isort` / `ruff` / `pre-commit`, all agreeing on one import order.
- Celery app wired (inert until Phase 1 needs it).

**Tenancy core** (`apps/core`)
- `tenancy.py`: current-tenant `ContextVar`, `tenant_context()`, `bypass_tenant()`,
  `TenantMissingError`.
- `models.py`: `TimeStampedModel`, `SoftDeleteMixin`, `TenantQuerySet`,
  fail-closed `TenantManager`, `TenantOwnedModel` with auto-stamping on save.
- `middleware.py`: `TenantMiddleware`, `UserLanguageMiddleware`.
- `storage.py`: `tenant_upload_to()` — uploads land under `media/t/<slug>/`.
- `checks.py`: `manage.py check` errors (core.E001) on any unscoped hospital model.

**Tenancy spine**
- `apps.tenants.Tenant` — identity only; Phase 1 adds status, trial, `paid_until`, plan.
- `apps.accounts.User` — custom user set from day 1 (Django cannot swap it later).
  Email login, unique installation-wide; `tenant` FK; `is_platform_staff`; a DB
  `CheckConstraint` guarantees platform staff have no hospital and hospital staff do.

**Shell**
- `/healthz` (app + database liveness), landing page, 400/403/404/500 pages.
- `static/css/base.css` (since removed) held placeholder `:root` tokens only — no literal colour lives
  anywhere else, so Phase 3 can take the palette over from the database.

**Test harness** — 36 tests, all passing
- Two-tenant fixtures (`tenant_a`, `tenant_b`, `user_a`, `user_b`, `platform_user`).
- `tests/testapp` — migration-less app with concrete tenant-owned models.
- Isolation: scoping, auto-stamping, cross-tenant `get(pk=...)`, cascade, bypass,
  soft delete, context restoration.
- Structural guards: every business model tenant-owned; `tenant` FK configured right;
  default manager scoped; no globally unique fields; `all_objects` / `bypass_tenant`
  confined to `core` and `platform`.
- Guards verified by deliberately adding an unscoped model: both `pytest` and
  `manage.py check` failed as intended, then it was removed.

### Decisions made during the phase
- **Custom `User` pulled forward from Phase 2** — `AUTH_USER_MODEL` cannot be changed
  after the first migration, so it had to land here.
- **Minimal `Tenant` pulled forward from Phase 1** — `TenantOwnedModel.tenant` needs
  something to point at. Commercial fields stay in Phase 1.
- **Email as the login field**, unique across the installation. Keeps authentication
  unambiguous before a tenant is known. Trade-off: one email is one hospital account;
  if staff must work at two hospitals, Phase 2 adds a membership table.
