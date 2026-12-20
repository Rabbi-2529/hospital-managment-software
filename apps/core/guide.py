"""The in-app guide: how to run the system, written for a hospital's administrator.

Each step may name a menu key (apps/core/navigation.py). The page shows where that is in
the menu and links to it when the reader may open it, so the guide never points at a page
somebody cannot reach. Strings are marked for translation and shown with gettext.
"""

from django.utils.translation import gettext_noop as N_

GUIDE = [
    {
        "id": "start",
        "icon": "bi-flag",
        "title": N_("Start here"),
        "intro": N_(
            "Everything the hospital does is in the menu on the left. It shows only what your role "
            "allows and your hospital's plan includes, so two people can see different menus."
        ),
        "steps": [
            (
                N_(
                    "Sign in with your email address and password. Choose English or বাংলা at the top of any page."
                ),
                None,
            ),
            (
                N_(
                    "The dashboard shows today's figures for the parts you look after. If you are on "
                    "the staff list, it also has your Check in button for the shift."
                ),
                "dashboard",
            ),
            (
                N_(
                    "The search box at the top finds patients, bills, appointments and other records "
                    "by name, phone or number."
                ),
                None,
            ),
            (
                N_(
                    "Your name at the top right opens My profile: your photo, password, language and "
                    "light or dark theme."
                ),
                None,
            ),
            (
                N_(
                    "For safety you are signed out after 30 minutes without use. After 8 wrong "
                    "passwords the account waits 15 minutes before it can try again."
                ),
                None,
            ),
        ],
    },
    {
        "id": "setup",
        "icon": "bi-gear",
        "title": N_("Set up your hospital (once)"),
        "intro": N_(
            "Do these in order before the first patient. Most lists are already filled with common "
            "entries: change them to match your hospital rather than starting from nothing."
        ),
        "steps": [
            (
                N_(
                    "Branding: your hospital's name, logo, address and phone. They appear on every "
                    "printed bill, receipt and report."
                ),
                "branding",
            ),
            (
                N_("Appearance: the colours of the system and whether it opens in light or dark."),
                "appearance",
            ),
            (
                N_(
                    "Branches: one for each building patients walk into. Every bill and admission "
                    "belongs to a branch."
                ),
                "branches",
            ),
            (N_("Departments: medicine, surgery, gynaecology and so on, in each branch."), "departments"),
            (
                N_(
                    "Services & prices: what you charge for, and the price. A branch can have its own "
                    "price for the same service."
                ),
                "services",
            ),
            (
                N_("Wards & beds: wards, rooms and beds, with the daily charge for each kind of bed."),
                "ward_board",
            ),
            (
                N_(
                    "Doctors: add each doctor with their department, consultation fee and the days "
                    "and hours they see patients."
                ),
                "doctors",
            ),
            (N_("Test catalogue: the lab tests you do, their price and normal ranges."), "lab_catalogue"),
            (
                N_(
                    "Medicines and suppliers: pick your medicines from the catalogue, add suppliers, "
                    "then enter the opening stock with batch numbers and expiry dates."
                ),
                "pharmacy_catalog",
            ),
            (
                N_("Insurers and employers: companies whose patients you bill instead of the patient."),
                "payers",
            ),
            (
                N_(
                    "Document numbering: how bill, receipt and patient numbers look. Set it once; "
                    "do not change it after you start."
                ),
                "series",
            ),
        ],
    },
    {
        "id": "people",
        "icon": "bi-people",
        "title": N_("Staff, roles and who can do what"),
        "intro": N_(
            "Each person signs in with their own account. What they can do comes from their role. "
            "Never share an account: the audit trail records who did everything."
        ),
        "steps": [
            (
                N_(
                    "Staff & users → Add staff member: name, email, role and a first password. Ask "
                    "them to change it in My profile when they first sign in."
                ),
                "users",
            ),
            (
                N_(
                    "Roles & permissions: the standard roles (doctor, nurse, receptionist, cashier, "
                    "pharmacist and others) are ready. To change one, copy it, adjust the ticks, and "
                    "give people the copy."
                ),
                "roles",
            ),
            (
                N_(
                    "When somebody leaves, edit them and untick Active. Their work stays on record; "
                    "they can no longer sign in. Do not delete them."
                ),
                "users",
            ),
            (
                N_("Login activity: who signed in, when and from where, and failed attempts."),
                "login_activity",
            ),
            (
                N_(
                    "Audit trail: every change, who made it, when, and what the record said before and "
                    "after. Something deleted by mistake can be put back from its line here."
                ),
                "audit",
            ),
        ],
    },
    {
        "id": "patient",
        "icon": "bi-person-heart",
        "title": N_("A patient's visit, from door to discharge"),
        "intro": N_(
            "How the departments pass a patient along. Each step is done by the person whose role it is."
        ),
        "steps": [
            (
                N_(
                    "Reception registers the patient: name, phone, age. If a similar patient already "
                    "exists it is shown: open that one instead of making a second record. The card "
                    "with the MRN and QR code prints from the patient's page."
                ),
                "patient_add",
            ),
            (
                N_(
                    "Book an appointment, or book a walk-in and check them in at once. Checked-in "
                    "patients get a token and appear in the OPD queue and on the waiting hall board."
                ),
                "appointment_book",
            ),
            (
                N_(
                    "The doctor opens My clinic, calls the next token, writes the notes, diagnosis "
                    "and prescription, orders tests, and signs. A signed note cannot be changed, only "
                    "added to."
                ),
                "clinic",
            ),
            (
                N_(
                    "Tests go to the lab worklist: collect the sample, enter results, and the "
                    "pathologist releases the report. Imaging works the same way."
                ),
                "lab",
            ),
            (
                N_("The prescription reaches the pharmacy, which sells or issues the medicines."),
                "pharmacy_queue",
            ),
            (
                N_(
                    "Everything charged collects on one bill. The cashier takes the payment and prints "
                    "the receipt."
                ),
                "billing",
            ),
            (
                N_(
                    "To admit: Admit a patient, choose the ward and bed. Bed charges are added every "
                    "night. To discharge, the doctor signs the discharge summary and orders discharge, "
                    "billing closes the bill, and the desk gives the gate pass, which frees the bed."
                ),
                "admit",
            ),
        ],
    },
    {
        "id": "money",
        "icon": "bi-cash-coin",
        "title": N_("Money: counters, bills and the books"),
        "intro": N_(
            "Every taka is taken at a counter that a named person opened, so the day always adds up."
        ),
        "steps": [
            (
                N_(
                    "Each cashier opens their counter at the start of the shift with the cash in the "
                    "drawer, and closes it at the end by counting. Money cannot be taken on a closed "
                    "counter."
                ),
                "billing_shift",
            ),
            (
                N_("All counters: see every cashier's shift and any difference when it was closed."),
                "billing_shifts",
            ),
            (
                N_("Daily collection: the day's money by counter and by kind of payment."),
                "billing_collections",
            ),
            (N_("Who owes us: unpaid bills, oldest first."), "billing_dues"),
            (
                N_("Refunds and credit notes need a reason and are kept on record against the bill."),
                "billing_refunds",
            ),
            (
                N_(
                    "Accounts: the books fill themselves from bills, sales, purchases and salaries. "
                    "Add other expenses and income here."
                ),
                "books",
            ),
        ],
    },
    {
        "id": "stock",
        "icon": "bi-capsule",
        "title": N_("Pharmacy and store"),
        "intro": N_(
            "Medicines and supplies are counted in and out, batch by batch, so nothing goes missing or out of date."
        ),
        "steps": [
            (
                N_(
                    "Orders and deliveries: order from a supplier, then receive what arrives against the order."
                ),
                "pharmacy_orders",
            ),
            (N_("Running out: what has fallen below its re-order level."), "pharmacy_alerts"),
            (N_("Expiry: what expires soon, so it can be sold first or returned."), "pharmacy_expiry"),
            (
                N_("Stock counts: count the shelf now and then; differences are recorded with a " "reason."),
                "pharmacy_counts",
            ),
            (
                N_(
                    "Store and assets: wards ask for supplies with a requisition, the store issues "
                    "them, and equipment is kept in the asset register with its repairs."
                ),
                "inventory_requisitions",
            ),
        ],
    },
    {
        "id": "hr",
        "icon": "bi-wallet2",
        "title": N_("Attendance, leave and salaries"),
        "intro": N_("If your plan includes HR and payroll."),
        "steps": [
            (
                N_(
                    "Staff check in and out with the button on their dashboard, or on the attendance machine."
                ),
                "hr_attendance",
            ),
            (N_("Leave: staff apply, and the person in charge approves."), "hr_leave"),
            (
                N_(
                    "Payroll: once a month, work the month out, check it, mark it paid, and print "
                    "the payslips."
                ),
                "hr_payroll",
            ),
            (N_("Everyone sees their own days and payslips under My attendance and pay."), "me"),
        ],
    },
    {
        "id": "reports",
        "icon": "bi-bar-chart-line",
        "title": N_("Reports and messages"),
        "intro": N_("Every list and report can be downloaded, printed, or sent by email on a schedule."),
        "steps": [
            (
                N_(
                    "Reports: choose the report and the dates. Download it as Excel, CSV or PDF, or "
                    "have it emailed every day, week or month."
                ),
                "reports",
            ),
            (
                N_(
                    "SMS and email accounts: enter your own SMS gateway and email details before "
                    "switching messages on. Nothing is sent until you do."
                ),
                "gateways",
            ),
            (
                N_("What messages say: the wording of appointment reminders, reports ready and bills."),
                "wording",
            ),
            (
                N_(
                    "Portal settings: let patients see their reports and bills and book online at "
                    "your hospital's own address."
                ),
                "portal_settings",
            ),
        ],
    },
    {
        "id": "apps",
        "icon": "bi-phone",
        "title": N_("On phones and computers"),
        "intro": N_("The system works in any up-to-date browser. It can also be installed as an app."),
        "steps": [
            (
                N_(
                    "On a computer, in Chrome or Edge: the install button at the right of the address "
                    "bar puts it on the desktop as its own window."
                ),
                None,
            ),
            (
                N_(
                    "On an Android phone, Chrome's menu → Install app. On an iPhone, Safari's Share → "
                    "Add to Home Screen."
                ),
                None,
            ),
            (
                N_(
                    "The Hospital app for staff and the My Hospital app for patients ask once for "
                    "your server's address; give the same address you use in the browser."
                ),
                None,
            ),
        ],
    },
    {
        "id": "trouble",
        "icon": "bi-life-preserver",
        "title": N_("When something is not right"),
        "intro": N_("The usual reasons, and what to do."),
        "steps": [
            (
                N_(
                    "Somebody cannot see a page: their role does not include it, or your plan does "
                    "not. Check their role under Roles & permissions."
                ),
                "roles",
            ),
            (
                N_(
                    "A red notice says records are read-only: the subscription or the licence has run "
                    "out. Everything can still be opened and printed; renew to record again."
                ),
                "subscription",
            ),
            (
                N_(
                    'Somebody forgot their password: they use "Forgotten your password?" on the '
                    "sign-in page, or you edit them and type a new one."
                ),
                "users",
            ),
            (
                N_(
                    "A record was changed or deleted by mistake: find it in the audit trail, which "
                    "shows the old values and can put a deleted record back."
                ),
                "audit",
            ),
        ],
    },
]
