"""Seeding a new hospital's roles."""

from django.conf import settings
from django.contrib.auth.models import Permission
from django.db.models import Q

from apps.core.tenancy import tenant_context

from .models import Role

#: Role name -> what it can reach.
#:
#: "*" means every permission in our own apps. Otherwise `models` lists
#: "app_label.modelname" entries with the verbs that role gets on each, so a role
#: definition reads as a sentence about the job rather than as forty permission codes.
#: Roles for modules that do not exist yet stay empty and are filled in by the phase
#: that builds them -- a role granting permissions on models nobody has written is
#: just a lie waiting to be believed.
VIEW = ("view",)
USE = ("view", "add", "change")
FULL = ("view", "add", "change", "delete")

PATIENT_RECORD = [
    ("patients.patient", USE),
    ("patients.patientallergy", USE),
    ("patients.chroniccondition", USE),
    ("patients.nextofkin", USE),
    ("patients.patientinsurance", USE),
    ("patients.patientdocument", USE),
]

#: The clinical note and everything hanging off it.
CLINICAL_RECORD = [
    ("emr.consultation", USE),
    ("emr.consultationdiagnosis", FULL),
    ("emr.vitals", USE),
    ("emr.prescription", USE),
    ("emr.prescriptionitem", FULL),
    ("emr.prescriptiontemplate", FULL),
    ("emr.favouritemedicine", FULL),
    ("emr.investigation", FULL),
    ("emr.certificate", USE),
    ("emr.consultationattachment", USE),
    ("emr.clinicalnotetemplate", VIEW),
]

APPOINTMENT_DESK = [
    ("appointments.appointment", USE),
    ("appointments.waitinglistentry", USE),
    ("appointments.reminder", VIEW),
    ("staff.doctor", VIEW),
    ("staff.speciality", VIEW),
    ("staff.availability", VIEW),
    ("staff.leave", VIEW),
]

MASTER_READ = [
    ("masters.branch", VIEW),
    ("masters.department", VIEW),
    ("masters.service", VIEW),
    ("masters.servicecategory", VIEW),
    ("masters.ward", VIEW),
    ("masters.room", VIEW),
    ("masters.bed", VIEW),
    ("masters.diagnosis", VIEW),
    ("masters.medicine", VIEW),
]

#: Makes up bills and takes money. Approving a discount or a refund, crediting a bill and
#: striking out a receipt belong to somebody who is not standing at the counter.
TILL = [
    ("masters.payer", VIEW),
    ("masters.service", VIEW),
    ("masters.discountreason", VIEW),
    ("masters.paymentmode", VIEW),
    ("billing.bill", ("view", "add")),
    ("billing.receipt", ("view", "add")),
    ("billing.refund", ("view", "add", "pay")),
    ("billing.creditnote", VIEW),
    ("billing.cashshift", ("view", "add")),
    ("billing.duenote", ("view", "add")),
    ("billing.claim", ("view", "add")),
    ("billing.package", VIEW),
]

DEFAULT_ROLES = {
    "Hospital Admin": {"description": "Full access to this hospital.", "apps": "*"},
    "Doctor": {
        "description": "Consultations, prescriptions and clinical records.",
        "models": PATIENT_RECORD
        + MASTER_READ
        + CLINICAL_RECORD
        + APPOINTMENT_DESK
        + [
            # A doctor orders tests and reads reports. Verifying and releasing them
            # is the pathologist's own permission, not something every doctor holds.
            ("lab.laborder", ("view", "add")),
            ("lab.laborderitem", ("view", "add")),
            ("lab.labresult", VIEW),
            ("lab.labtest", VIEW),
            ("lab.labparameter", VIEW),
            ("lab.labpackage", VIEW),
            ("lab.labsection", VIEW),
            ("staff.rosterentry", VIEW),
            ("radiology.imagingstudy", ("view", "add")),
            ("radiology.imagingprocedure", VIEW),
            # Admits, sees, prescribes and sends home. Closing the bill and opening
            # the gate are other people's acts.
            ("ipd.admission", USE + ("discharge",)),
            ("ipd.wardround", USE),
            ("ipd.nursingnote", VIEW),
            ("ipd.medicationorder", USE),
            ("ipd.medicationdose", VIEW),
            ("ipd.fluidentry", VIEW),
            ("ipd.dietorder", USE),
            ("ipd.consentform", USE),
            ("ipd.dischargesummary", USE),
            ("ipd.deathrecord", ("view", "add")),
            # Asks for an operation, runs the checks and writes it up. Who gets which
            # theatre when is the theatre manager's decision.
            ("theatre.surgery", ("view", "add", "run")),
            ("theatre.operationnote", USE),
            ("emergency.emergencyvisit", USE + ("triage",)),
            ("emergency.medicolegalcase", USE),
            ("pharmacy.sale", VIEW),
            # Asks for blood and reports a reaction. What is given is the blood bank's answer.
            ("bloodbank.bloodrequest", ("view", "add", "change")),
            ("bloodbank.bloodissue", ("view", "report")),
            ("ambulance.trip", ("view", "add")),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
        ],
    },
    "Nurse": {
        "description": "Ward and nursing duties.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientallergy", USE),
            ("patients.chroniccondition", VIEW),
            ("patients.nextofkin", USE),
            ("patients.patientdocument", VIEW),
            # Nurses take vitals. That is a reading, not a clinical note, and the
            # split is why vitals are their own model.
            ("emr.vitals", USE),
            ("emr.consultation", VIEW),
            ("appointments.appointment", ("view", "change")),
            ("lab.laborder", VIEW),
            ("lab.labresult", VIEW),
            ("radiology.imagingstudy", VIEW),
            ("ipd.admission", ("view", "change")),
            ("ipd.bedstay", ("view", "manage")),
            ("ipd.wardround", VIEW),
            ("ipd.nursingnote", USE),
            # Gives medicines, does not order them.
            ("ipd.medicationorder", VIEW),
            ("ipd.medicationdose", USE),
            ("ipd.fluidentry", USE),
            ("ipd.dietorder", USE),
            ("ipd.consentform", USE),
            ("ipd.dischargesummary", VIEW),
            # The ward hands the body over, so it records who to.
            ("ipd.deathrecord", ("view", "change")),
            ("theatre.surgery", ("view", "run")),
            ("theatre.operationnote", VIEW),
            ("emergency.emergencyvisit", USE + ("triage",)),
            ("pharmacy.sale", VIEW),
            # Asks for blood and reports a reaction. What is given is the blood bank's answer.
            ("bloodbank.bloodrequest", ("view", "add", "change")),
            ("bloodbank.bloodissue", ("view", "report")),
            ("ambulance.trip", ("view", "add")),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
            ("inventory.maintenancejob", ("view", "add")),
        ]
        + MASTER_READ,
    },
    "Receptionist": {
        "description": "Registration, appointments and front desk.",
        "models": [
            ("patients.patient", USE),
            ("patients.nextofkin", USE),
            ("patients.patientinsurance", USE),
            ("patients.patientdocument", USE),
            # Not allergies: a receptionist should not be recording clinical facts.
            ("patients.patientmerge", VIEW),
        ]
        + APPOINTMENT_DESK
        + [
            ("masters.branch", VIEW),
            ("masters.department", VIEW),
            ("masters.service", VIEW),
            ("masters.servicecategory", VIEW),
            ("ipd.admission", ("view", "add", "change", "release")),
            ("ipd.bedstay", ("view", "manage")),
            # Puts somebody on the board. How ill they are is not reception's to say.
            ("emergency.emergencyvisit", ("view", "add")),
            # Takes the call and books the ambulance. Sending it is the coordinator's.
            ("ambulance.trip", USE),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
            # Looks at somebody's papers and gives them a code for the patient portal.
            ("portal.portalaccount", ("view", "change")),
            ("portal.portallink", VIEW),
            ("portal.portalinvite", ("view", "add")),
            ("notifications.message", ("view", "resend")),
        ]
        + TILL,
    },
    "Cashier": {
        "description": "Makes up bills, takes payments and pays approved refunds.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientinsurance", VIEW),
            ("ipd.admission", VIEW),
            ("ipd.ipdcharge", VIEW),
            ("portal.onlinepayment", VIEW),
        ]
        + TILL,
    },
    "Accountant": {
        "description": "Billing, payments and financial reports.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientinsurance", USE),
            ("masters.service", VIEW),
            ("masters.servicecategory", VIEW),
            ("masters.serviceprice", VIEW),
            ("masters.tax", VIEW),
            ("masters.discountreason", VIEW),
            ("masters.paymentmode", VIEW),
            ("masters.payer", USE),
            ("staff.doctor", VIEW),
            ("billing.bill", ("view", "add", "approve", "cancel", "writeoff", "report")),
            ("billing.receipt", ("view", "add", "void")),
            ("billing.refund", ("view", "add", "approve", "pay")),
            ("billing.creditnote", ("view", "add")),
            ("billing.cashshift", ("view", "add", "check")),
            ("billing.duenote", ("view", "add")),
            ("billing.claim", USE),
            ("billing.settlement", ("view", "add")),
            ("billing.package", USE),
            ("billing.commissionentry", VIEW),
            ("billing.commissionpayout", ("view", "add")),
            # Pays the salaries. Who earns what, and for how many days, is HR's.
            ("hrm.payrollrun", ("view", "pay")),
            ("hrm.payslip", VIEW),
            ("hrm.loan", ("view", "pay")),
            # Decides about a payment the company wants looked at.
            ("portal.onlinepayment", ("view", "change")),
            ("reports.reportschedule", FULL),
            ("ambulance.trip", ("view", "report")),
            # What the stores and the equipment are worth, and what was paid for them.
            ("inventory.itemlevel", VIEW),
            ("inventory.itemreceipt", VIEW),
            ("inventory.asset", VIEW),
            ("ipd.admission", ("view", "finalise", "clear")),
            ("ipd.ipdcharge", USE),
            ("pharmacy.sale", VIEW + ("report",)),
            ("pharmacy.supplierinvoice", USE),
            ("pharmacy.supplierpayment", ("view", "add")),
            ("pharmacy.supplier", VIEW),
            ("pharmacy.purchaseorder", VIEW),
            ("pharmacy.goodsreceipt", VIEW),
            # Keeps the books: the chart, the journal, expenses and money moved.
            ("accounting.account", USE + ("report",)),
            ("accounting.journalentry", ("view", "add")),
            ("accounting.moneyentry", ("view", "add")),
            ("accounting.fundmove", ("view", "add")),
        ],
    },
    "Lab Technician": {
        "description": "Sample collection and result entry.",
        "models": [
            ("patients.patient", VIEW),
            ("masters.service", VIEW),
            ("masters.diagnosis", VIEW),
            ("lab.laborder", USE),
            ("lab.laborderitem", USE),
            ("lab.sample", FULL),
            ("lab.labresult", USE),
            ("lab.labtest", VIEW),
            ("lab.labparameter", VIEW),
            ("lab.labreferencerange", VIEW),
            ("lab.labsection", VIEW),
            ("lab.labpackage", VIEW),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
            # Deliberately no verify and no release: entering a value and signing it
            # off are two acts by two people, which is the safety property the whole
            # workflow exists for.
        ],
    },
    "Pathologist": {
        "description": "Verifies and releases laboratory reports.",
        "models": [
            ("patients.patient", VIEW),
            ("lab.laborder", USE + ("verify", "release")),
            ("lab.laborderitem", USE),
            ("lab.sample", USE),
            ("lab.labresult", USE),
            ("lab.labresulthistory", VIEW),
            ("lab.labtest", FULL),
            ("lab.labparameter", FULL),
            ("lab.labreferencerange", FULL),
            ("lab.labsection", FULL),
            ("lab.labpackage", FULL),
            ("emr.consultation", VIEW),
        ],
    },
    "Radiographer": {
        "description": "Schedules scans, takes the pictures.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientallergy", VIEW),
            ("radiology.imagingstudy", USE),
            ("radiology.imagingfile", USE),
            ("radiology.imagingprocedure", VIEW),
            ("radiology.machine", VIEW),
            ("radiology.modality", VIEW),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
            # No report: the person who took the picture does not sign what it shows.
        ],
    },
    "Radiologist": {
        "description": "Reads scans and signs the reports.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientallergy", VIEW),
            ("patients.chroniccondition", VIEW),
            ("emr.consultation", VIEW),
            ("radiology.imagingstudy", USE + ("report",)),
            ("radiology.imagingreport", USE),
            ("radiology.reportaddendum", ("view", "add")),
            ("radiology.imagingfile", USE),
            ("radiology.imagingprocedure", FULL),
            ("radiology.reporttemplate", FULL),
            ("radiology.machine", VIEW),
            ("radiology.modality", VIEW),
        ],
    },
    "Pharmacist": {
        "description": "Sells, dispenses, buys and counts medicines.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientallergy", VIEW),
            ("masters.medicinecategory", VIEW),
            ("masters.medicine", USE),
            ("masters.unit", VIEW),
            ("emr.prescription", VIEW),
            ("emr.prescriptionitem", VIEW),
            ("pharmacy.sale", ("view", "add")),
            ("pharmacy.salereturn", ("view", "add")),
            ("pharmacy.stocklevel", ("view", "adjust")),
            ("pharmacy.stockmove", VIEW),
            ("pharmacy.shelfrule", USE),
            ("pharmacy.batch", VIEW),
            ("pharmacy.store", VIEW),
            ("pharmacy.supplier", USE),
            ("pharmacy.stocktransfer", USE),
            ("pharmacy.purchaseorder", USE),
            ("pharmacy.goodsreceipt", ("view", "add")),
            # Enters the supplier's bill, does not pay it, and does not approve a
            # discount on a sale they are making themselves.
            ("pharmacy.supplierinvoice", ("view", "add")),
            ("pharmacy.customer", USE),
            ("pharmacy.customerpayment", ("view", "add")),
            ("pharmacy.promotion", VIEW),
            ("pharmacy.quotation", ("view", "add")),
            ("pharmacy.stockcount", ("view", "add")),
            ("pharmacy.transferrequest", USE),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
        ],
    },
    "Pharmacy Manager": {
        "description": "Runs the pharmacy: prices, margins, discounts and supplier bills.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientallergy", VIEW),
            ("masters.medicinecategory", FULL),
            ("masters.medicine", FULL),
            ("masters.unit", VIEW),
            ("masters.discountreason", VIEW),
            ("masters.paymentmode", VIEW),
            ("emr.prescription", VIEW),
            ("emr.prescriptionitem", VIEW),
            ("pharmacy.sale", ("view", "add", "approve", "report")),
            ("pharmacy.salereturn", ("view", "add")),
            ("pharmacy.stocklevel", ("view", "adjust")),
            ("pharmacy.stockmove", VIEW),
            ("pharmacy.shelfrule", FULL),
            ("pharmacy.batch", VIEW),
            ("pharmacy.store", USE),
            ("pharmacy.supplier", FULL),
            ("pharmacy.stocktransfer", USE),
            ("pharmacy.purchaseorder", USE),
            ("pharmacy.goodsreceipt", ("view", "add")),
            ("pharmacy.supplierinvoice", USE),
            ("pharmacy.supplierpayment", ("view", "add")),
            ("pharmacy.customer", USE),
            ("pharmacy.customerpayment", ("view", "add")),
            ("pharmacy.promotion", USE),
            ("pharmacy.quotation", ("view", "add")),
            ("pharmacy.stockcount", USE),
            ("pharmacy.transferrequest", USE),
            ("reports.reportschedule", FULL),
        ],
    },
    "Theatre Manager": {
        "description": "Gives operations a theatre, a time and a team.",
        "models": [
            ("patients.patient", VIEW),
            ("patients.patientallergy", VIEW),
            ("ipd.admission", VIEW),
            ("ipd.consentform", USE),
            ("theatre.surgery", USE + ("book", "run")),
            ("theatre.operationnote", VIEW),
            ("theatre.theatre", USE),
            ("theatre.procedure", USE),
            ("theatre.checklistitem", FULL),
            ("masters.branch", VIEW),
            ("masters.department", VIEW),
            ("masters.service", VIEW),
            ("pharmacy.stocklevel", VIEW),
            ("pharmacy.stocktransfer", USE),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
            ("inventory.maintenancejob", ("view", "add")),
        ],
    },
    "Inventory Manager": {
        "description": "Store, requisitions and assets.",
        "models": [
            ("masters.unit", USE),
            ("masters.branch", VIEW),
            ("masters.department", VIEW),
            ("inventory.itemcategory", FULL),
            ("inventory.item", FULL),
            ("inventory.storeroom", USE),
            ("inventory.itemlevel", ("view", "change", "adjust")),
            ("inventory.itemmove", VIEW),
            ("inventory.itemreceipt", ("view", "add")),
            ("inventory.requisition", USE + ("approve", "issue")),
            ("inventory.stockcount", USE + ("close",)),
            ("inventory.assetcategory", FULL),
            ("inventory.asset", USE + ("dispose",)),
            ("inventory.maintenancejob", USE),
            ("inventory.servicecontract", USE),
            ("pharmacy.supplier", USE),
            ("pharmacy.supplierinvoice", ("view", "add")),
        ],
    },
    "Blood Bank Officer": {
        "description": "Donors, blood stock, cross-matching and issue.",
        "models": [
            ("patients.patient", VIEW),
            ("ipd.admission", VIEW),
            ("bloodbank.donor", USE),
            ("bloodbank.camp", FULL),
            ("bloodbank.donation", USE),
            ("bloodbank.screening", ("view", "add")),
            ("bloodbank.bloodcomponent", USE),
            ("bloodbank.bloodminimum", USE),
            ("bloodbank.bloodunit", USE + ("discard",)),
            ("bloodbank.bloodrequest", USE),
            ("bloodbank.crossmatch", ("view", "add")),
            ("bloodbank.bloodissue", USE + ("report",)),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
        ],
    },
    "Ambulance Coordinator": {
        "description": "Books, sends and looks after the ambulances.",
        "models": [
            ("patients.patient", ("view", "add")),
            ("masters.branch", VIEW),
            ("emergency.emergencyvisit", ("view", "add")),
            ("ambulance.ambulance", USE),
            ("ambulance.driver", USE),
            ("ambulance.trip", USE + ("dispatch", "report")),
            ("ambulance.fuelfill", USE),
            ("ambulance.upkeep", USE),
            ("inventory.requisition", ("view", "add")),
            ("inventory.item", VIEW),
        ],
    },
    "HR": {
        "description": "Staff records, attendance, leave and payroll.",
        "models": [
            ("masters.branch", VIEW),
            ("masters.department", VIEW),
            ("masters.designation", FULL),
            ("masters.shift", FULL),
            ("masters.holiday", FULL),
            ("staff.rosterentry", FULL),
            ("hrm.employee", USE + ("exit", "report")),
            ("hrm.contract", USE),
            ("hrm.staffdocument", USE),
            ("hrm.attendance", USE + ("approve",)),
            ("hrm.leavetype", FULL),
            ("hrm.leaveapplication", USE + ("approve",)),
            ("hrm.leaveadjustment", ("view", "add")),
            ("hrm.payitem", FULL),
            ("hrm.salarystructure", USE),
            ("hrm.salary", ("view", "add")),
            # Makes the payroll up. Approving it, and lending money, is the hospital's
            # own decision, and paying it is the accountant's job.
            ("hrm.loan", ("view", "add")),
            ("hrm.payrollrun", USE),
            ("hrm.payslip", VIEW),
            ("reports.reportschedule", FULL),
        ],
    },
}


def local_app_labels():
    return {label.rsplit(".", 1)[-1] for label in settings.LOCAL_APPS}


def ensure_default_roles(tenant):
    """Create this hospital's standard roles, topping up Hospital Admin as phases add models.

    Safe to re-run: existing roles keep their name and description, and only Hospital
    Admin has its permission set refreshed.
    """
    created = []
    # Called during provisioning, where no tenant is active yet.
    with tenant_context(tenant):
        for name, spec in DEFAULT_ROLES.items():
            role, was_created = Role.objects.get_or_create(
                tenant=tenant, name=name, defaults={"description": spec["description"], "is_system": True}
            )
            if was_created:
                created.append(role)
            if spec.get("apps") == "*":
                role.permissions.set(
                    Permission.objects.filter(content_type__app_label__in=local_app_labels())
                )
            elif was_created:
                # Only on creation: once a hospital has tuned a role, re-running this
                # must not quietly undo their work. Hospital Admin is the exception,
                # above, because it is defined as "everything" and would otherwise
                # fall behind every phase that adds a model.
                role.permissions.set(_permissions_for(spec.get("models", [])))
    return created


def _permissions_for(entries):
    """Turn [("patients.patient", ("view", "add"))] into the Permission rows."""
    wanted = set()
    for label, verbs in entries:
        app_label, model = label.split(".")
        wanted |= {(app_label, f"{verb}_{model}") for verb in verbs}
    if not wanted:
        return Permission.objects.none()
    query = Q()
    for app_label, codename in wanted:
        query |= Q(content_type__app_label=app_label, codename=codename)
    return Permission.objects.filter(query)


def sync_role_permissions(tenant):
    """Bring this hospital's Hospital Admin role up to date with the current build.

    Roles are created once, at provisioning. A hospital provisioned before a phase
    shipped therefore has an admin role that cannot reach anything that phase added --
    which is how a hospital admin came to get a 403 on the patient list the day
    Phase 7 landed. Deployments run this; `ensure_default_roles` alone is not enough
    because it only ever fires for new hospitals.
    """
    with tenant_context(tenant):
        changed = []
        for name, spec in DEFAULT_ROLES.items():
            role = Role.objects.filter(tenant=tenant, name=name).first()
            if role is None or spec.get("apps") != "*":
                continue
            before = set(role.permissions.values_list("pk", flat=True))
            role.permissions.set(Permission.objects.filter(content_type__app_label__in=local_app_labels()))
            after = set(role.permissions.values_list("pk", flat=True))
            if before != after:
                changed.append((role.name, len(after - before)))
        return changed


def grant_new_module_access(tenant):
    """Give this hospital's standard roles the access later phases defined for them.

    Adds only, and only for a model the role cannot touch at all. A doctor role that
    predates the consultation module gets it; one the hospital has cut down from
    "change" to "view" stays cut down. What this cannot tell apart is a model nobody
    had heard of and one the hospital deliberately closed completely, which is why it
    is asked for by name rather than run on every deployment.
    """
    with tenant_context(tenant):
        changed = []
        for name, spec in DEFAULT_ROLES.items():
            role = Role.objects.filter(tenant=tenant, name=name).first()
            if role is None or spec.get("apps") == "*":
                continue
            held = set(role.permissions.values_list("content_type_id", flat=True))
            new = list(_permissions_for(spec.get("models", [])).exclude(content_type_id__in=held))
            if new:
                role.permissions.add(*new)
                changed.append((role.name, len(new)))
        return changed
