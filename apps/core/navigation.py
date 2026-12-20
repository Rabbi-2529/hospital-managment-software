"""The sidebar, as data.

Each phase appends its own section. `build_menu` drops anything the signed-in person
lacks permission for, so the menu is also the access map.
"""

from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_noop as N_

from apps.subscriptions.features import PRESCRIBING

MENU = [
    {
        "label": N_("Dashboard"),
        "icon": "home",
        "key": "dashboard",
        "url": "core:dashboard",
    },
    {
        "label": N_("Reports"),
        "icon": "list",
        "key": "reports",
        "url": "reports:home",
        # Any one of these opens at least one report.
        "perm": (
            "reports.activity_reportschedule",
            "billing.report_bill",
            "pharmacy.report_sale",
            "hrm.report_employee",
            "accounting.report_account",
            "lab.verify_laborder",
            "radiology.report_imagingstudy",
        ),
    },
    {
        "label": N_("Help & guide"),
        "icon": "list",
        "key": "guide",
        "url": "core:guide",
    },
    {
        "label": N_("Get the app"),
        "icon": "list",
        "key": "get_app",
        "url": "core:get_app",
    },
    {
        "label": N_("Administration"),
        "icon": "users",
        "children": [
            {
                "label": N_("Staff & users"),
                "key": "users",
                "url": "accounts:user_list",
                "perm": "accounts.view_user",
            },
            {
                "label": N_("Roles & permissions"),
                "key": "roles",
                "url": "accounts:role_list",
                "perm": "accounts.view_role",
            },
            {
                "label": N_("Login activity"),
                "key": "login_activity",
                "url": "accounts:login_activity",
                "perm": "accounts.view_user",
            },
            {
                "label": N_("Audit trail"),
                "key": "audit",
                "url": "audit:list",
                "perm": "audit.view_auditentry",
            },
        ],
    },
    {
        "label": N_("Patients"),
        "icon": "users",
        "children": [
            {
                "label": N_("All patients"),
                "key": "patients",
                "url": "patients:list",
                "perm": "patients.view_patient",
            },
            {
                "label": N_("Register a patient"),
                "key": "patient_add",
                "url": "patients:add",
                "perm": "patients.add_patient",
            },
            {
                "label": N_("Possible duplicates"),
                "key": "patient_duplicates",
                "url": "patients:duplicates",
                "perm": "patients.view_patient",
            },
        ],
    },
    {
        "label": N_("Appointments"),
        "icon": "calendar",
        "children": [
            {
                "label": N_("OPD queue"),
                "key": "queue",
                "url": "appointments:queue",
                "perm": "appointments.view_appointment",
            },
            {
                "label": N_("All appointments"),
                "key": "appointments",
                "url": "appointments:list",
                "perm": "appointments.view_appointment",
            },
            {
                "label": N_("Book an appointment"),
                "key": "appointment_book",
                "url": "appointments:book",
                "perm": "appointments.add_appointment",
            },
            {
                "label": N_("Calendar"),
                "key": "appointment_calendar",
                "url": "appointments:calendar",
                "perm": "appointments.view_appointment",
            },
            {
                "label": N_("Waiting list"),
                "key": "waiting_list",
                "url": "appointments:waiting_list",
                "perm": "appointments.view_waitinglistentry",
            },
            {
                "label": N_("Waiting hall board"),
                "key": "board",
                "url": "appointments:board",
                "perm": "appointments.view_appointment",
            },
        ],
    },
    {
        "label": N_("Consultations"),
        "icon": "stethoscope",
        "children": [
            {
                "label": N_("My clinic"),
                "key": "clinic",
                "url": "emr:clinic",
                "perm": "emr.add_consultation",
            },
            {
                "label": N_("All consultations"),
                "key": "consultations",
                "url": "emr:list",
                "perm": "emr.view_consultation",
            },
        ],
    },
    {
        "label": N_("Laboratory"),
        "icon": "flask",
        "children": [
            {
                "label": N_("Worklist"),
                "key": "lab",
                "url": "lab:worklist",
                "perm": "lab.view_laborder",
            },
            {
                "label": N_("Lab orders"),
                "key": "lab_orders",
                "url": "lab:order_list",
                "perm": "lab.view_laborder",
            },
            {
                "label": N_("Test catalogue"),
                "key": "lab_catalogue",
                "url": "lab:catalogue",
                "perm": "lab.view_labtest",
            },
        ],
    },
    {
        "label": N_("Imaging"),
        "icon": "scan",
        "children": [
            {
                "label": N_("Imaging worklist"),
                "key": "imaging",
                "url": "radiology:worklist",
                "perm": "radiology.view_imagingstudy",
            },
            {
                "label": N_("Imaging diary"),
                "key": "imaging_diary",
                "url": "radiology:diary",
                "perm": "radiology.view_imagingstudy",
            },
            {
                "label": N_("All studies"),
                "key": "imaging_studies",
                "url": "radiology:list",
                "perm": "radiology.view_imagingstudy",
            },
        ],
    },
    {
        "label": N_("Emergency"),
        "icon": "pulse",
        "children": [
            {
                "label": N_("Emergency board"),
                "key": "emergency_board",
                "url": "emergency:board",
                "perm": "emergency.view_emergencyvisit",
            },
            {
                "label": N_("Casualty register"),
                "key": "emergency_register",
                "url": "emergency:register",
                "perm": "emergency.view_emergencyvisit",
            },
            {
                "label": N_("Medico-legal register"),
                "key": "emergency_cases",
                "url": "emergency:cases",
                "perm": "emergency.view_medicolegalcase",
            },
        ],
    },
    {
        "label": N_("Inpatients"),
        "icon": "bed",
        "children": [
            {
                "label": N_("Bed board"),
                "key": "bed_board",
                "url": "ipd:board",
                "perm": "ipd.view_admission",
            },
            {
                "label": N_("Patients in the wards"),
                "key": "admissions",
                "url": "ipd:list",
                "perm": "ipd.view_admission",
            },
            {
                "label": N_("Admit a patient"),
                "key": "admit",
                "url": "ipd:admit",
                "perm": "ipd.add_admission",
            },
            {
                "label": N_("Medicine round"),
                "key": "medicine_round",
                "url": "ipd:medicine_round",
                "perm": "ipd.view_medicationorder",
            },
            {
                "label": N_("Death register"),
                "key": "death_register",
                "url": "ipd:death_register",
                "perm": "ipd.view_deathrecord",
            },
        ],
    },
    {
        "label": N_("Operation theatre"),
        "icon": "scissors",
        "children": [
            {
                "label": N_("Theatre diary"),
                "key": "theatre_diary",
                "url": "theatre:diary",
                "perm": "theatre.view_surgery",
            },
            {
                "label": N_("Operations"),
                "key": "theatre_list",
                "url": "theatre:list",
                "perm": "theatre.view_surgery",
            },
            {
                "label": N_("Operations we do"),
                "key": "procedures",
                "url": "masters:list",
                "url_kwargs": {"slug": "procedures"},
                "perm": "theatre.view_procedure",
            },
            {
                "label": N_("Safety checks"),
                "key": "theatre-checks",
                "url": "masters:list",
                "url_kwargs": {"slug": "theatre-checks"},
                "perm": "theatre.view_checklistitem",
            },
        ],
    },
    {
        "label": N_("Pharmacy"),
        "icon": "pill",
        "children": [
            {
                "label": N_("Pharmacy today"),
                "key": "pharmacy",
                "url": "pharmacy:home",
                "perm": "pharmacy.view_stocklevel",
            },
            {
                "label": N_("Till"),
                "key": "pharmacy_till",
                "url": "pharmacy:till",
                "perm": "pharmacy.add_sale",
            },
            {
                "label": N_("Cash register"),
                "key": "pharmacy_register",
                "url": "pharmacy:register",
                "perm": "pharmacy.add_sale",
            },
            {
                "label": N_("Counter"),
                "key": "pharmacy_counter",
                "url": "pharmacy:counter",
                "perm": "pharmacy.add_sale",
            },
            {
                "label": N_("Prescriptions"),
                "key": "pharmacy_queue",
                "url": "pharmacy:queue",
                "modules": PRESCRIBING,
                "perm": "pharmacy.add_sale",
            },
            {
                "label": N_("Customers"),
                "key": "pharmacy_customers",
                "url": "pharmacy:customers",
                "perm": "pharmacy.view_customer",
            },
            {
                "label": N_("Quotations"),
                "key": "pharmacy_quotations",
                "url": "pharmacy:quotations",
                "perm": "pharmacy.view_quotation",
            },
            {
                "label": N_("Promotions"),
                "key": "pharmacy_promotions",
                "url": "pharmacy:promotions",
                "perm": "pharmacy.view_promotion",
            },
            {
                "label": N_("Sales"),
                "key": "pharmacy_sales",
                "url": "pharmacy:sales",
                "perm": "pharmacy.view_sale",
            },
            {
                "label": N_("Stock"),
                "key": "pharmacy_stock",
                "url": "pharmacy:stock",
                "perm": "pharmacy.view_stocklevel",
            },
            {
                "label": N_("Running out"),
                "key": "pharmacy_alerts",
                "url": "pharmacy:alerts",
                "perm": "pharmacy.view_stocklevel",
            },
            {
                "label": N_("Expiry"),
                "key": "pharmacy_expiry",
                "url": "pharmacy:expiry",
                "perm": "pharmacy.view_stocklevel",
            },
            {
                "label": N_("Stock counts"),
                "key": "pharmacy_counts",
                "url": "pharmacy:counts",
                "perm": "pharmacy.view_stockcount",
            },
            {
                "label": N_("Stock requests"),
                "key": "pharmacy_requests",
                "url": "pharmacy:requests",
                "perm": "pharmacy.view_transferrequest",
            },
            {
                "label": N_("Transfers"),
                "key": "pharmacy_transfers",
                "url": "pharmacy:transfers",
                "perm": "pharmacy.view_stocktransfer",
            },
            {
                "label": N_("Orders and deliveries"),
                "key": "pharmacy_orders",
                "url": "pharmacy:orders",
                "perm": "pharmacy.view_purchaseorder",
            },
            {
                "label": N_("Supplier bills"),
                "key": "pharmacy_invoices",
                "url": "pharmacy:invoices",
                "perm": "pharmacy.view_supplierinvoice",
            },
            {
                "label": N_("Day book"),
                "key": "pharmacy_daybook",
                "url": "pharmacy:day_book",
                "perm": "pharmacy.report_sale",
            },
            {
                "label": N_("Margins"),
                "key": "pharmacy_margins",
                "url": "pharmacy:margins",
                "perm": "pharmacy.report_sale",
            },
            {
                "label": N_("Written off"),
                "key": "pharmacy_written_off",
                "url": "pharmacy:written_off",
                "perm": "pharmacy.view_stockmove",
            },
            {
                "label": N_("Controlled drugs"),
                "key": "pharmacy_controlled",
                "url": "pharmacy:controlled",
                "perm": "pharmacy.view_stockmove",
            },
            {
                "label": N_("Medicines"),
                "key": "medicines",
                "url": "masters:list",
                "url_kwargs": {"slug": "medicines"},
                "perm": "masters.view_medicine",
            },
            {
                "label": N_("Medicine catalogue"),
                "key": "pharmacy_catalog",
                "url": "pharmacy:catalog",
                "perm": "masters.add_medicine",
            },
            {
                "label": N_("Barcode labels"),
                "key": "pharmacy_labels",
                "url": "pharmacy:labels",
                "perm": "masters.view_medicine",
            },
            {
                "label": N_("Till settings"),
                "key": "pharmacy_settings",
                "url": "pharmacy:settings",
                "perm": "pharmacy.change_store",
            },
            {
                "label": N_("Suppliers"),
                "key": "suppliers",
                "url": "masters:list",
                "url_kwargs": {"slug": "suppliers"},
                "perm": "pharmacy.view_supplier",
            },
        ],
    },
    {
        "label": N_("Blood bank"),
        "icon": "heart",
        "children": [
            {
                "label": N_("Blood bank today"),
                "key": "bloodbank",
                "url": "bloodbank:home",
                "perm": "bloodbank.view_bloodunit",
            },
            {
                "label": N_("Blood requests"),
                "key": "bloodbank_requests",
                "url": "bloodbank:requests",
                "perm": "bloodbank.view_bloodrequest",
            },
            {
                "label": N_("Blood stock"),
                "key": "bloodbank_stock",
                "url": "bloodbank:units",
                "perm": "bloodbank.view_bloodunit",
            },
            {
                "label": N_("Blood issued"),
                "key": "bloodbank_issues",
                "url": "bloodbank:issues",
                "perm": "bloodbank.view_bloodissue",
            },
            {
                "label": N_("Donors"),
                "key": "bloodbank_donors",
                "url": "bloodbank:donors",
                "perm": "bloodbank.view_donor",
            },
            {
                "label": N_("Donations"),
                "key": "bloodbank_donations",
                "url": "bloodbank:donations",
                "perm": "bloodbank.view_donation",
            },
            {
                "label": N_("Donation camps"),
                "key": "bloodbank_camps",
                "url": "bloodbank:camps",
                "perm": "bloodbank.view_camp",
            },
        ],
    },
    {
        "label": N_("Ambulance"),
        "icon": "pulse",
        "children": [
            {
                "label": N_("Ambulances now"),
                "key": "ambulance",
                "url": "ambulance:home",
                "perm": "ambulance.view_trip",
            },
            {
                "label": N_("Trips"),
                "key": "ambulance_trips",
                "url": "ambulance:trips",
                "perm": "ambulance.view_trip",
            },
            {
                "label": N_("Ambulance calendar"),
                "key": "ambulance_calendar",
                "url": "ambulance:calendar",
                "perm": "ambulance.view_trip",
            },
            {
                "label": N_("Vehicles"),
                "key": "ambulance_vehicles",
                "url": "ambulance:vehicles",
                "perm": "ambulance.view_ambulance",
            },
            {
                "label": N_("What they cost"),
                "key": "ambulance_report",
                "url": "ambulance:report",
                "perm": "ambulance.report_trip",
            },
        ],
    },
    {
        "label": N_("Billing"),
        "icon": "card",
        "children": [
            {
                "label": N_("Billing desk"),
                "key": "billing",
                "url": "billing:home",
                "perm": "billing.view_bill",
            },
            {
                "label": N_("Bills"),
                "key": "billing_bills",
                "url": "billing:bills",
                "perm": "billing.view_bill",
            },
            {
                "label": N_("Receipts"),
                "key": "billing_receipts",
                "url": "billing:receipts",
                "perm": "billing.view_receipt",
            },
            {
                "label": N_("Who owes us"),
                "key": "billing_dues",
                "url": "billing:dues",
                "perm": "billing.view_bill",
            },
            {
                "label": N_("Insurance claims"),
                "key": "billing_claims",
                "url": "billing:claims",
                "perm": "billing.view_claim",
            },
            {
                "label": N_("Refunds"),
                "key": "billing_refunds",
                "url": "billing:refunds",
                "perm": "billing.view_refund",
            },
            {
                "label": N_("Credit notes"),
                "key": "billing_credits",
                "url": "billing:credit_notes",
                "perm": "billing.view_creditnote",
            },
            {
                "label": N_("My counter"),
                "key": "billing_shift",
                "url": "billing:my_shift",
                "perm": "billing.add_cashshift",
            },
            {
                "label": N_("All counters"),
                "key": "billing_shifts",
                "url": "billing:shifts",
                "perm": "billing.view_cashshift",
            },
            {
                "label": N_("Daily collection"),
                "key": "billing_collections",
                "url": "billing:collections",
                "perm": "billing.report_bill",
            },
            {
                "label": N_("Doctors' commission"),
                "key": "billing_commission",
                "url": "billing:commissions",
                "perm": "billing.view_commissionentry",
            },
            {
                "label": N_("Packages"),
                "key": "billing_packages",
                "url": "billing:packages",
                "perm": "billing.view_package",
            },
            {
                "label": N_("Insurers and employers"),
                "key": "payers",
                "url": "masters:list",
                "url_kwargs": {"slug": "payers"},
                "perm": "masters.view_payer",
            },
        ],
    },
    {
        "label": N_("Store and assets"),
        "icon": "list",
        "children": [
            {
                "label": N_("Store today"),
                "key": "inventory",
                "url": "inventory:home",
                "perm": "inventory.view_itemlevel",
            },
            {
                "label": N_("Requisitions"),
                "key": "inventory_requisitions",
                "url": "inventory:requisitions",
                "perm": "inventory.view_requisition",
            },
            {
                "label": N_("Store stock"),
                "key": "inventory_stock",
                "url": "inventory:stock",
                "perm": "inventory.view_itemlevel",
            },
            {
                "label": N_("Store deliveries"),
                "key": "inventory_receipts",
                "url": "inventory:receipts",
                "perm": "inventory.view_itemreceipt",
            },
            {
                "label": N_("Stock counts"),
                "key": "inventory_counts",
                "url": "inventory:counts",
                "perm": "inventory.view_stockcount",
            },
            {
                "label": N_("Use by department"),
                "key": "inventory_use",
                "url": "inventory:use_report",
                "perm": "inventory.view_itemreceipt",
            },
            {
                "label": N_("Assets"),
                "key": "assets",
                "url": "inventory:assets",
                "perm": "inventory.view_asset",
            },
            {
                "label": N_("Asset values"),
                "key": "asset_register",
                "url": "inventory:register",
                "perm": "inventory.view_asset",
            },
            {
                "label": N_("Repairs"),
                "key": "maintenance",
                "url": "inventory:jobs",
                "perm": "inventory.view_maintenancejob",
            },
            {
                "label": N_("Service contracts"),
                "key": "contracts",
                "url": "inventory:contracts",
                "perm": "inventory.view_servicecontract",
            },
            {
                "label": N_("Store items"),
                "key": "items",
                "url": "masters:list",
                "url_kwargs": {"slug": "items"},
                "perm": "inventory.view_item",
            },
        ],
    },
    {
        "label": N_("Doctors & staff"),
        "icon": "users",
        "children": [
            {
                "label": N_("Doctors"),
                "key": "doctors",
                "url": "staff:doctor_list",
                "perm": "staff.view_doctor",
            },
            {
                "label": N_("Find a doctor"),
                "key": "directory",
                "url": "staff:directory",
                "perm": "staff.view_doctor",
            },
            {
                "label": N_("Duty roster"),
                "key": "roster",
                "url": "staff:roster",
                "perm": "staff.view_rosterentry",
            },
        ],
    },
    {
        "label": N_("HR and payroll"),
        "icon": "users",
        "children": [
            {
                "label": N_("HR today"),
                "key": "hr",
                "url": "hrm:home",
                "perm": "hrm.view_employee",
            },
            {
                "label": N_("Staff"),
                "key": "hr_staff",
                "url": "hrm:employees",
                "perm": "hrm.view_employee",
            },
            {
                "label": N_("Attendance"),
                "key": "hr_attendance",
                "url": "hrm:attendance",
                "perm": "hrm.view_attendance",
            },
            {
                "label": N_("Attendance register"),
                "key": "hr_register",
                "url": "hrm:register",
                "perm": "hrm.view_attendance",
            },
            {
                "label": N_("Overtime"),
                "key": "hr_overtime",
                "url": "hrm:overtime",
                "perm": "hrm.approve_attendance",
            },
            {
                "label": N_("Leave"),
                "key": "hr_leave",
                "url": "hrm:leaves",
                "perm": "hrm.view_leaveapplication",
            },
            {
                "label": N_("Leave balances"),
                "key": "hr_balances",
                "url": "hrm:balances",
                "perm": "hrm.view_leaveapplication",
            },
            {
                "label": N_("Payroll"),
                "key": "hr_payroll",
                "url": "hrm:runs",
                "perm": "hrm.view_payrollrun",
            },
            {
                "label": N_("Loans and advances"),
                "key": "hr_loans",
                "url": "hrm:loans",
                "perm": "hrm.view_loan",
            },
            {
                "label": N_("Salary structures"),
                "key": "hr_structures",
                "url": "hrm:structures",
                "perm": "hrm.view_salarystructure",
            },
            {
                "label": N_("HR reports"),
                "key": "hr_reports",
                "url": "hrm:reports",
                "perm": "hrm.report_employee",
            },
            {
                # Everybody's own: checking in and out, their leave and their payslips.
                "label": N_("My attendance and pay"),
                "key": "me",
                "url": "hrm:me",
                "modules": ("hr",),
                "staff_only": True,
            },
        ],
    },
    {
        "label": N_("Accounts"),
        "icon": "card",
        "children": [
            {
                "label": N_("The books today"),
                "key": "books",
                "url": "accounting:home",
                "perm": "accounting.view_account",
            },
            {
                "label": N_("Expenses and income"),
                "key": "books_expenses",
                "url": "accounting:money",
                "perm": "accounting.view_moneyentry",
            },
            {
                "label": N_("Money moved"),
                "key": "books_moves",
                "url": "accounting:moves",
                "perm": "accounting.view_fundmove",
            },
            {
                "label": N_("Journal"),
                "key": "books_journal",
                "url": "accounting:journal",
                "perm": "accounting.view_journalentry",
            },
            {
                "label": N_("Chart of accounts"),
                "key": "books_chart",
                "url": "accounting:chart",
                "perm": "accounting.view_account",
            },
        ],
    },
    {
        "label": N_("Online and messages"),
        "icon": "users",
        "children": [
            {
                "label": N_("Messages sent"),
                "key": "messages",
                "url": "notifications:messages",
                "perm": "notifications.view_message",
            },
            {
                "label": N_("What messages say"),
                "key": "wording",
                "url": "notifications:wording",
                "perm": "notifications.view_messagetemplate",
            },
            {
                "label": N_("SMS and email accounts"),
                "key": "gateways",
                "url": "notifications:gateways",
                "perm": "notifications.view_gateway",
            },
            {
                "label": N_("Portal accounts"),
                "key": "portal_accounts",
                "url": "online:accounts",
                "perm": "portal.view_portalaccount",
            },
            {
                "label": N_("Online payments"),
                "key": "portal_payments",
                "url": "online:payments",
                "perm": "portal.view_onlinepayment",
            },
            {
                "label": N_("Portal settings"),
                "key": "portal_settings",
                "url": "online:settings",
                "perm": "portal.change_portalsetting",
            },
        ],
    },
    {
        "label": N_("Other systems"),
        "icon": "settings",
        "children": [
            {
                "label": N_("API keys"),
                "key": "api_keys",
                "url": "integrations:keys",
                "perm": "api.view_apikey",
            },
            {
                "label": N_("Apps signed in"),
                "key": "api_sessions",
                "url": "integrations:sessions",
                "perm": "api.view_apisession",
            },
            {
                "label": N_("Webhooks"),
                "key": "webhooks",
                "url": "integrations:webhooks",
                "perm": "api.view_webhook",
            },
        ],
    },
    {
        "label": N_("Master data"),
        "icon": "list",
        "children": [
            {
                "label": N_("All lists"),
                "key": "masters",
                "url": "masters:index",
                "perm": "masters.view_branch",
            },
            {
                "label": N_("Branches"),
                "key": "branches",
                "url": "masters:list",
                "url_kwargs": {"slug": "branches"},
                "perm": "masters.view_branch",
            },
            {
                "label": N_("Departments"),
                "key": "departments",
                "url": "masters:list",
                "url_kwargs": {"slug": "departments"},
                "perm": "masters.view_department",
            },
            {
                "label": N_("Services & prices"),
                "key": "services",
                "url": "masters:list",
                "url_kwargs": {"slug": "services"},
                "perm": "masters.view_service",
            },
            {
                "label": N_("Wards & beds"),
                "key": "ward_board",
                "url": "masters:ward_board",
                "perm": "masters.view_bed",
            },
            {
                "label": N_("Document numbering"),
                "key": "series",
                "url": "masters:series",
                "perm": "masters.view_documentseries",
            },
        ],
    },
    {
        "label": N_("Account"),
        "icon": "card",
        "children": [
            {
                "label": N_("Subscription"),
                "key": "subscription",
                "url": "subscription:overview",
                "perm": "subscriptions.view_platforminvoice",
            },
        ],
    },
    {
        "label": N_("Settings"),
        "icon": "settings",
        "children": [
            {
                "label": N_("Branding"),
                "key": "branding",
                "url": "branding:identity",
                "perm": "branding.change_siteidentity",
            },
            {
                "label": N_("Appearance"),
                "key": "appearance",
                "url": "branding:appearance",
                "perm": "branding.change_themesetting",
            },
            {
                "label": N_("Palette library"),
                "key": "presets",
                "url": "branding:preset_list",
                "perm": "branding.view_themepreset",
            },
        ],
    },
]


def menu_keys():
    return {item["key"] for group in MENU for item in group.get("children", [group]) if "key" in item}


def _visible(item, user):
    # A page that needs a module besides its own app's (the prescription queue needs
    # doctors who prescribe) names it; the hospital's plan must include one of them.
    modules = item.get("modules")
    tenant = getattr(user, "tenant", None)
    if modules and tenant is not None and not any(tenant.includes(key) for key in modules):
        return False
    # For somebody whose sign-in is a staff record: their own attendance and pay.
    if item.get("staff_only") and getattr(user, "employee", None) is None:
        return False
    perm = item.get("perm")
    if not perm:
        return True
    return any(user.has_perm(name) for name in ([perm] if isinstance(perm, str) else perm))


def _resolve(item):
    """The item's href, or None when the route does not exist yet.

    `url_kwargs` lets one route serve several entries -- the registry-driven master
    lists all live behind `masters:list` with a different slug.
    """
    try:
        return reverse(item["url"], kwargs=item.get("url_kwargs"))
    except NoReverseMatch:
        return None


def build_menu(user):
    """Menu tree for this user, permitted items only.

    Each entry keeps its English `label`, which other code matches on, and gains `text`,
    the label in the reader's language, for showing.

    Which one is current is the template's business: a view says so with
    `active_menu`, and a context processor cannot see what the view put in the
    context.
    """
    if not user.is_authenticated:
        return []

    sections = []
    for entry in MENU:
        children = entry.get("children")
        if children:
            allowed = []
            for child in children:
                if not _visible(child, user):
                    continue
                url = _resolve(child)
                if url is None:
                    continue
                allowed.append({**child, "href": url, "text": gettext(child["label"])})
            if allowed:
                sections.append({**entry, "children": allowed, "text": gettext(entry["label"])})
        else:
            if not _visible(entry, user):
                continue
            url = _resolve(entry)
            if url is None:
                continue
            sections.append({**entry, "href": url, "children": [], "text": gettext(entry["label"])})
    return sections


#: The sidebar's headings, as in MediPOS: a heading over a few sections, each section one
#: line with an icon that folds its pages open underneath. Dashboard and Reports sit at
#: the top with no heading. A section of MENU left out of here still shows, under
#: "More", so a new page is never lost; a test says so.
MENU_GROUPS = [
    {"title": "", "sections": ("Dashboard", "Reports", "Help & guide", "Get the app")},
    {"title": N_("Patients"), "sections": ("Patients", "Appointments", "Consultations")},
    {
        "title": N_("Clinical"),
        "sections": ("Laboratory", "Imaging", "Emergency", "Inpatients", "Operation theatre"),
    },
    {"title": N_("Services"), "sections": ("Blood bank", "Ambulance")},
    {"title": N_("Pharmacy & store"), "sections": ("Pharmacy", "Store and assets")},
    {"title": N_("Money"), "sections": ("Billing", "Accounts")},
    {"title": N_("People"), "sections": ("Doctors & staff", "HR and payroll")},
    {
        "title": N_("Administration"),
        "sections": (
            "Administration",
            "Master data",
            "Online and messages",
            "Other systems",
            "Settings",
            "Account",
        ),
    },
]

#: Bootstrap Icons, one for each section.
ICONS = {
    "Dashboard": "bi-speedometer2",
    "Reports": "bi-bar-chart-line",
    "Help & guide": "bi-question-circle",
    "Get the app": "bi-phone",
    "Patients": "bi-people",
    "Appointments": "bi-calendar2-check",
    "Consultations": "bi-clipboard2-pulse",
    "Laboratory": "bi-droplet-half",
    "Imaging": "bi-radioactive",
    "Emergency": "bi-heart-pulse",
    "Inpatients": "bi-hospital",
    "Operation theatre": "bi-scissors",
    "Blood bank": "bi-droplet",
    "Ambulance": "bi-truck",
    "Pharmacy": "bi-capsule",
    "Store and assets": "bi-box-seam",
    "Billing": "bi-receipt",
    "Doctors & staff": "bi-person-badge",
    "HR and payroll": "bi-wallet2",
    "Accounts": "bi-journal-bookmark",
    "Administration": "bi-shield-lock",
    "Master data": "bi-database",
    "Online and messages": "bi-chat-dots",
    "Other systems": "bi-plug",
    "Settings": "bi-gear",
    "Account": "bi-credit-card",
}


def build_sidebar(sections):
    """`build_menu`'s sections under MediPOS-style headings, with icons, empty headings dropped."""
    found = {section["label"]: section for section in sections}
    placed, groups = set(), []
    for group in MENU_GROUPS:
        placed.update(group["sections"])
        groups.append({"title": group["title"], "items": [found[n] for n in group["sections"] if n in found]})
    rest = [section for section in sections if section["label"] not in placed]
    if rest:
        groups.append({"title": N_("More"), "items": rest})
    for group in groups:
        # `title` and each `label` stay English: they are what the groups are matched on.
        # `heading` and `text` are what is shown, in the reader's language.
        group["heading"] = gettext(group["title"]) if group["title"] else ""
        group["items"] = [
            {
                **item,
                "icon_class": ICONS.get(item["label"], "bi-circle"),
                "child_keys": [child.get("key") for child in item["children"]],
            }
            for item in group["items"]
        ]
    return [group for group in groups if group["items"]]


def navigation(request):
    """Context processor: `menu`, and the sidebar built from it, on every page."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"menu": [], "sidebar": []}
    menu = build_menu(user)
    return {"menu": menu, "sidebar": build_sidebar(menu)}
