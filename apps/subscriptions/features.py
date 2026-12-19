"""Which modules a hospital may use.

One registry, read by the plan editor, the sidebar, the platform console and
`tenant.can()`. A module missing from here cannot be sold, hidden or granted, which is
the point: the list of sellable things lives in one place.
"""

from django.utils.translation import gettext_lazy as _

#: key -> (label, description). Keys match the app/module they gate.
MODULES = {
    "opd": (_("OPD & appointments"), _("Outpatient queue, appointments, consultation notes.")),
    "ipd": (_("IPD & wards"), _("Admissions, bed management, daily rounds.")),
    "emergency": (_("Emergency & OT"), _("Casualty register and operation theatre scheduling.")),
    "lab": (_("Laboratory"), _("Test catalogue, sample tracking, result entry and reports.")),
    "radiology": (_("Radiology"), _("Imaging orders, modality worklist, report templates.")),
    "pharmacy": (_("Pharmacy"), _("Dispensing, stock, batch and expiry tracking.")),
    "inventory": (_("Inventory & assets"), _("Central store, requisitions, asset register.")),
    "billing": (_("Billing & finance"), _("Patient billing, packages, insurance, day book.")),
    "bloodbank": (_("Blood bank"), _("Donor register, stock by group, cross-matching.")),
    "ambulance": (_("Ambulance"), _("Fleet, trips and call log.")),
    "hr": (_("HR & payroll"), _("Attendance, check-in and check-out, leave, salary processing.")),
    "accounting": (
        _("Accounts"),
        _("Double-entry books: journal, ledgers, profit and loss, balance sheet."),
    ),
    "portal": (_("Patient portal"), _("Patients view reports and book appointments online.")),
    "api": (_("REST API"), _("Token access for integrations and mobile apps.")),
}

MODULE_KEYS = list(MODULES)


#: Patients and doctors belong to any plan that sees patients. A plan with the pharmacy
#: alone (a medicine shop) sells to walk-in customers and has no patient register.
CLINICAL = ("opd", "ipd", "emergency", "lab", "radiology", "bloodbank", "billing")

#: The modules in which a doctor writes prescriptions.
PRESCRIBING = ("opd", "ipd", "emergency")

#: The module an app's permissions belong to: a hospital whose plan has none of the
#: modules listed for an app (or for "app.model") is not given those permissions, so its menu, its pages,
#: its dashboard figures and its reports go with them. An app not listed here (accounts,
#: settings, master lists, reports, notices) belongs to every plan.
APP_MODULES = {
    "patients": CLINICAL,
    "staff": CLINICAL + ("hr",),
    "appointments": ("opd",),
    "emr": ("opd", "ipd", "emergency"),
    "lab": ("lab",),
    "radiology": ("radiology",),
    "ipd": ("ipd",),
    "emergency": ("emergency",),
    "theatre": ("emergency",),
    "pharmacy": ("pharmacy",),
    "inventory": ("inventory",),
    "billing": ("billing",),
    "bloodbank": ("bloodbank",),
    "ambulance": ("ambulance",),
    "hrm": ("hr",),
    "accounting": ("accounting",),
    "portal": ("portal",),
    "api": ("api",),
    # The shared lists, one by one: a shop has no wards, and no insurers to bill.
    "masters.ward": ("ipd",),
    "masters.room": ("ipd",),
    "masters.bed": ("ipd",),
    "masters.bedtype": ("ipd",),
    "masters.block": ("ipd",),
    "masters.floor": ("ipd",),
    "masters.payer": ("billing",),
    "masters.diagnosis": ("opd", "ipd", "emergency"),
    "masters.service": CLINICAL,
    "masters.servicecategory": CLINICAL,
    "masters.serviceprice": CLINICAL,
    "masters.designation": CLINICAL + ("hr",),
    "masters.shift": CLINICAL + ("hr",),
    "masters.medicine": ("pharmacy", "opd", "ipd", "emergency"),
    "masters.medicinecategory": ("pharmacy", "opd", "ipd", "emergency"),
}

#: URL namespaces whose app label is not their own name.
NAMESPACE_APPS = {"online": "portal", "integrations": "api"}


def app_included(tenant, app_label, model=None):
    """May this hospital's people be given `app_label`'s permissions at all?

    `model` narrows it to one model of the app, where a shared app's models belong to
    different modules (masters).
    """
    modules = APP_MODULES.get(f"{app_label}.{model}") if model else None
    if modules is None:
        modules = APP_MODULES.get(app_label)
    return modules is None or any(tenant.includes(key) for key in modules)


def module_choices():
    return [(key, label) for key, (label, _desc) in MODULES.items()]


def module_label(key):
    entry = MODULES.get(key)
    return entry[0] if entry else key


def normalise(keys):
    """Drop anything not in the registry, keep registry order."""
    wanted = set(keys or [])
    return [key for key in MODULE_KEYS if key in wanted]
