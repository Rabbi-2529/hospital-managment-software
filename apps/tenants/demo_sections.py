"""The rest of the demo hospital: one section per menu that seed_demo did not reach yet.

Each section works through the same services the screens use, so numbers, stock, the
books and the reports agree. A section leaves itself out when its menu already has
records, which is what lets `seed_demo --into SLUG` run again on a hospital and only
fill what is still empty. A section that fails is rolled back on its own and named,
and the others still run.

Most services stamp "now" and refuse a time in the past, as they should for real
work. History is made by doing the thing now and then moving its dates back.
"""

import secrets
import traceback
from datetime import datetime, time, timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

COMPLAINTS = [
    ("Fever for 3 days", "Viral fever", "Plenty of fluids, rest. Paracetamol when the fever is high."),
    ("Cough and cold", "Upper respiratory tract infection", "Steam inhalation, warm water."),
    ("Burning in the chest after meals", "Gastritis", "Small meals, avoid oily food, no late dinner."),
    ("Headache, dizziness", "Hypertension", "Less salt, walk 30 minutes a day, check BP weekly."),
    ("Joint pain in both knees", "Osteoarthritis of knee", "Weight control, knee exercises."),
    ("Loose motion since yesterday", "Acute gastroenteritis", "ORS after every loose motion."),
    ("Itchy rash on the arms", "Allergic dermatitis", "Avoid the soap that started it."),
    ("Frequent urination, thirst", "Type 2 diabetes mellitus", "Diet chart given, check sugar fasting."),
    ("Lower back pain", "Mechanical low back pain", "Hot compress, avoid lifting heavy things."),
    ("Sore throat", "Acute pharyngitis", "Warm salt-water gargle three times a day."),
]
ER_CASES = [
    ("Road traffic accident, cut on the forehead", "road"),
    ("Chest pain for one hour", ""),
    ("High fever with fits", ""),
    ("Fell from a roof, pain in the right arm", "fall"),
    ("Burn on the hand from hot oil", "burn"),
    ("Shortness of breath", ""),
    ("Severe abdominal pain", ""),
    ("Took unknown tablets", "poison"),
]
ADMIT_REASONS = [
    ("Pneumonia", "Community acquired pneumonia"),
    ("Uncontrolled diabetes", "Diabetic ketoacidosis"),
    ("Acute appendicitis", "Acute appendicitis"),
    ("Dengue fever with low platelets", "Dengue fever"),
    ("Stroke, weakness of the left side", "Cerebrovascular accident"),
    ("Severe dehydration", "Acute gastroenteritis with dehydration"),
    ("Gall stone pain", "Cholelithiasis"),
    ("Heart failure", "Congestive cardiac failure"),
    ("Fracture of the right femur", "Fracture shaft of femur"),
    ("Asthma attack", "Acute severe asthma"),
]
PROCEDURES = [
    ("Appendicectomy", 60, False),
    ("Laparoscopic cholecystectomy", 90, False),
    ("Inguinal hernia repair", 75, True),
    ("Caesarean section", 60, False),
    ("Open reduction and internal fixation", 120, True),
]
STORE_ITEMS = [
    ("WARD", "Bed sheet", "BEDSHEET"),
    ("LINEN", "Pillow cover", "PILLOWCV"),
    ("CLEAN", "Floor cleaner 5 L", "FLOORCLN"),
    ("CLEAN", "Hand wash 500 ml", "HANDWASH"),
    ("STAT", "A4 paper ream", "A4REAM"),
    ("STAT", "Ball pen (box)", "PENBOX"),
    ("WARD", "Patient gown", "GOWN"),
    ("KITCH", "Food tray", "FOODTRAY"),
]
ASSETS = [
    ("X-ray machine", "Siemens", "2500000"),
    ("Ultrasound machine", "GE", "1800000"),
    ("Patient monitor", "Philips", "350000"),
    ("Defibrillator", "Zoll", "420000"),
    ("Air conditioner (OT)", "Daikin", "120000"),
    ("Generator 100 kVA", "Cummins", "1500000"),
]
EXPENSES = [
    ("Electricity bill", "15000"),
    ("Water bill", "3500"),
    ("Internet bill", "2500"),
    ("Generator fuel", "8000"),
    ("Cleaning service", "12000"),
    ("Printing and stationery", "2200"),
    ("Repair of a ward fan", "1800"),
    ("Office tea and snacks", "1500"),
]
DONOR_GROUPS = ["A+", "B+", "O+", "AB+", "O+", "B+", "A+", "O-", "B+", "O+", "A-", "AB+"]


class DemoSections:
    """Mixed into the seed_demo command: `self.random`, `self.stdout` and `self.name()` come from it."""

    # ------------------------------------------------------------------ the frame

    def section(self, label, model, work, *args, present=None):
        """Run one menu's work in its own savepoint, unless the menu already has records."""
        from django.apps import apps

        Model = apps.get_model(model)
        if present() if present else Model.objects.exists():
            self.stdout.write(f"  {label}: already has records, left as it is")
            return None
        try:
            with transaction.atomic():
                said = work(*args)
        except Exception as exc:  # one menu failing must not cost the others theirs
            self.failed.append(label)
            self.stderr.write(f"  {label}: not added ({type(exc).__name__}: {exc})")
            if self.verbosity > 1:
                self.stderr.write(traceback.format_exc())
            return None
        self.stdout.write(f"  {label}: {said}")
        return said

    def furnish_more(self, tenant, branch, admin):
        """Every menu after the first six, in the order their records depend on each other."""
        from django.apps import apps

        from apps.patients.models import Patient
        from apps.staff.models import Doctor

        self.failed = getattr(self, "failed", [])
        self.dead, self.admitted = set(), set()
        self.tenant, self.branch, self.admin = tenant, branch, admin
        self.now = timezone.localtime()
        self.today = timezone.localdate()
        self.doctors = list(Doctor.objects.filter(user__is_active=True).select_related("user").order_by("pk"))
        self.people_by_role = self._people_by_role(tenant)
        self.living = list(Patient.objects.filter(is_deceased=False).order_by("pk"))
        if not self.doctors or len(self.living) < 20:
            self.stdout.write("  The other menus need doctors and at least 20 patients: left out.")
            return
        self.section("Commission rules", "staff.CommissionRule", self.commission_rules)
        self.section("Consultations", "emr.Consultation", self.consultations)
        self.section("Imaging", "radiology.ImagingStudy", self.imaging)
        self.section("Emergency", "emergency.EmergencyVisit", self.emergency)
        self.section("Inpatients", "ipd.Admission", self.inpatients)
        self.section("Operation theatre", "theatre.Surgery", self.theatre)
        self.section("Blood bank", "bloodbank.Donor", self.blood_bank)
        self.section("Ambulance", "ambulance.Ambulance", self.ambulance)
        self.section("Pharmacy sales and buying", "pharmacy.Customer", self.pharmacy_more)
        self.section("Billing: refunds, claims, packages", "billing.Refund", self.billing_more)
        self.section("Store and assets", "inventory.Item", self.store)
        self.section("Duty roster", "staff.RosterEntry", self.roster)
        self.section("HR and payroll", "hrm.Employee", self.hr)
        self.section("Accounts: expenses and money moved", "accounting.MoneyEntry", self.money)
        self.section(
            "Messages",
            "notifications.Message",
            self.messages,
            # The app writes some itself (admissions, reports); only this section's own count.
            present=lambda: apps.get_model("notifications.Message")
            .objects.filter(reference__startswith="DEMO-")
            .exists(),
        )
        self.section("Online accounts", "portal.PortalAccount", self.online)
        try:
            with transaction.atomic():
                closed = self.close_counters()
            self.stdout.write(f"  Counters: {closed} closed and checked")
        except Exception as exc:
            self.failed.append("Counters")
            self.stderr.write(f"  Counters: not closed ({type(exc).__name__}: {exc})")

    # ---------------------------------------------------------------- messages

    def last_message(self):
        from apps.notifications.models import Message

        return Message._base_manager.order_by("-pk").values_list("pk", flat=True).first() or 0

    def hold_messages(self, after):
        """Nothing the demo causes may reach a telephone: its patients' numbers are made up, and
        a made-up number can be somebody's real one. Runs before the demo's transaction commits,
        so the sending worker never sees these messages waiting."""
        from apps.notifications.models import Message, MessageState

        return (
            Message._base_manager.filter(pk__gt=after)
            .exclude(state__in=(MessageState.SENT, MessageState.FAILED, MessageState.SKIPPED))
            .update(state=MessageState.SKIPPED, error="Demo record: not sent.")
        )

    # ---------------------------------------------------------------- helpers

    def _people_by_role(self, tenant):
        from apps.accounts.models import Role

        User = get_user_model()
        out = {}
        for role in Role.objects.filter(tenant=tenant):
            out[role.name] = list(
                User.objects.filter(tenant=tenant, is_active=True, roles=role).order_by("pk").distinct()
            )
        return out

    def someone(self, role, n=0):
        people = self.people_by_role.get(role) or []
        return people[n % len(people)] if people else self.admin

    def pick_patients(self, how_many, *, exclude=(), adult=True, gender=None, fresh=True):
        """Patients nobody else in this run is using yet; with fresh=False, anybody alive and not
        on a ward, for the menus where one patient may turn up twice (bills, trips, blood)."""
        taken = set(exclude) | (self.busy if fresh else set()) | self.dead | self.admitted
        chosen = []
        for patient in self.random.sample(self.living, len(self.living)):
            if patient.pk in taken or patient.is_deceased:
                continue
            age = patient.age_years if hasattr(patient, "age_years") else None
            if adult and age is not None and age < 18:
                continue
            if gender and patient.gender != gender:
                continue
            chosen.append(patient)
            if fresh:
                self.busy.add(patient.pk)
            if len(chosen) == how_many:
                break
        return chosen

    @property
    def busy(self):
        if not hasattr(self, "_busy"):
            self._busy = set()
        return self._busy

    def at(self, days_back, hour, minute=0):
        day = self.today - timedelta(days=days_back)
        return timezone.make_aware(datetime.combine(day, time(hour, minute)))

    def mode(self, code):
        from apps.masters.models import PaymentMode

        return PaymentMode.objects.get(code=code)

    def medicines(self):
        from apps.masters.models import Medicine

        return list(Medicine.objects.filter(is_active=True).order_by("pk")[:10])

    def shift_for(self, user):
        from apps.billing import cash

        return cash.current_shift(user) or cash.open_shift(
            user=user, branch=self.branch, opening_cash=D("2000"), counter="Front desk"
        )

    # ------------------------------------------------------------- commission

    def commission_rules(self):
        from apps.staff.models import CommissionBasis, CommissionMethod, CommissionRule

        for doctor in self.doctors:
            CommissionRule.objects.create(
                tenant=self.tenant,
                doctor=doctor,
                basis=CommissionBasis.CONSULTATION,
                method=CommissionMethod.PERCENT,
                value=D(self.random.choice(["60", "70", "80"])),
                valid_from=self.today - timedelta(days=365),
            )
            CommissionRule.objects.create(
                tenant=self.tenant,
                doctor=doctor,
                basis=CommissionBasis.REFERRAL,
                method=CommissionMethod.PERCENT,
                value=D("10"),
                valid_from=self.today - timedelta(days=365),
            )
        return f"{len(self.doctors) * 2} rules"

    # ----------------------------------------------------------- consultations

    def consultations(self):
        from apps.appointments import services as appointments
        from apps.appointments.models import Appointment, AppointmentStatus
        from apps.emr import services as emr
        from apps.emr.models import Consultation

        medicines = self.medicines()
        done = list(
            Appointment.objects.filter(status=AppointmentStatus.COMPLETED)
            .select_related("patient", "doctor__user")
            .order_by("-start_at")[:60]
        )
        signed = 0
        for appt in done:
            if appt.patient.is_deceased:
                continue
            complaint, diagnosis, advice = self.random.choice(COMPLAINTS)
            actor = appt.doctor.user
            note = emr.start_consultation(
                tenant=self.tenant,
                patient=appt.patient,
                doctor=appt.doctor,
                branch=self.branch,
                actor=actor,
                appointment=appt,
                chief_complaint=complaint,
                history_present=f"{complaint}. No similar illness before.",
                examination="Looks well. Chest clear. Abdomen soft, non-tender.",
                advice=advice,
            )
            emr.record_vitals(
                consultation=note,
                actor=actor,
                systolic=self.random.randint(105, 150),
                diastolic=self.random.randint(65, 95),
                pulse=self.random.randint(64, 100),
                temperature=D(self.random.choice(["98.4", "98.6", "99.2", "100.4", "101.2"])),
                respiratory_rate=self.random.randint(14, 22),
            )
            emr.set_diagnoses(note, [{"text": diagnosis, "is_primary": True}], actor=actor)
            if medicines:
                lines = []
                for medicine in self.random.sample(medicines, self.random.randint(1, 3)):
                    lines.append(
                        {
                            "medicine": medicine,
                            "dose": "1 tablet",
                            "frequency": self.random.choice(["1+0+1", "1+1+1", "0+0+1"]),
                            "duration": self.random.choice(["5 days", "7 days", "14 days"]),
                            "route": "oral",
                            "instructions": "after meals",
                            "quantity": 10,
                        }
                    )
                emr.save_prescription(note, lines, actor=actor)
            emr.sign(note, actor=actor)
            seen = appt.start_at + timedelta(minutes=3)
            Consultation.objects.filter(pk=note.pk).update(
                seen_at=seen, signed_at=seen + timedelta(minutes=10)
            )
            signed += 1
        # Today: some patients waiting, some being seen, so "My clinic" and the queue have people.
        today = list(
            Appointment.objects.filter(
                status=AppointmentStatus.BOOKED, start_at__date=self.today, patient__is_deceased=False
            )
            .select_related("patient", "doctor__user")
            .order_by("start_at")[:12]
        )
        drafts = 0
        for n, appt in enumerate(today):
            if n % 3 == 0:
                complaint, _diagnosis, _advice = self.random.choice(COMPLAINTS)
                emr.start_consultation(
                    tenant=self.tenant,
                    patient=appt.patient,
                    doctor=appt.doctor,
                    branch=self.branch,
                    actor=appt.doctor.user,
                    appointment=appt,
                    chief_complaint=complaint,
                )
                drafts += 1
            elif n % 3 == 1:
                appointments.check_in(appt, actor=self.someone("Receptionist"))
        return f"{signed} signed notes, {drafts} being written today"

    # ------------------------------------------------------------------ imaging

    def imaging(self):
        from apps.radiology import services as rad
        from apps.radiology.models import ImagingProcedure, ImagingStudy, Machine, Modality

        machines = {}
        for code, name in (("XR", "X-ray room 1"), ("US", "Ultrasound room"), ("CT", "CT scanner")):
            modality = Modality.objects.filter(code=code).first()
            if modality:
                machines[code] = Machine.objects.get_or_create(
                    tenant=self.tenant, branch=self.branch, modality=modality, name=name
                )[0]
        procedures = list(
            ImagingProcedure.objects.filter(is_active=True, modality__code__in=list(machines)).select_related(
                "modality"
            )
        )
        if not procedures:
            return "no imaging procedures to order"
        radiographer = self.someone("Radiographer")
        stages = ["ordered"] * 4 + ["scheduled"] * 3 + ["started"] * 2 + ["drafted"] * 3 + ["reported"] * 6
        slot = self.now.replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
        made = 0
        for n, (stage, patient) in enumerate(
            zip(stages, self.pick_patients(len(stages), fresh=False), strict=False)
        ):
            procedure = procedures[n % len(procedures)]
            doctor = self.doctors[n % len(self.doctors)]
            (study,) = rad.request_studies(
                tenant=self.tenant,
                patient=patient,
                branch=self.branch,
                procedures=[procedure],
                doctor=doctor,
                actor=doctor.user,
                clinical_note=self.random.choice(COMPLAINTS)[0],
            )
            made += 1
            if stage == "ordered":
                continue
            if stage == "scheduled":
                rad.schedule(
                    study,
                    when=slot + timedelta(hours=n),
                    machine=machines[procedure.modality.code],
                    actor=radiographer,
                )
                continue
            pregnancy = ""
            if patient.gender == "female" and procedure.modality.uses_radiation:
                pregnancy = "not_pregnant"
            rad.start(study, actor=radiographer, pregnancy_check=pregnancy)
            if stage == "started":
                continue
            rad.complete(
                study,
                actor=radiographer,
                contrast_given="Iohexol 50 ml IV" if procedure.uses_contrast else "",
            )
            rad.save_report(
                study,
                technique="Standard views.",
                findings="No bony injury. Soft tissues normal. No collection.",
                impression="Normal study." if n % 2 else "No acute abnormality seen.",
                actor=doctor.user,
            )
            if stage == "reported":
                rad.sign_report(study, actor=doctor.user)
            back = self.random.randint(1, 20)
            ImagingStudy.objects.filter(pk=study.pk).update(ordered_at=self.now - timedelta(days=back))
        return f"{made} studies on {len(machines)} machines"

    # ---------------------------------------------------------------- emergency

    def emergency(self):
        from apps.emergency import services as er
        from apps.emergency.models import EmergencyVisit

        nurse = self.someone("Nurse")
        visits = 0
        total = max(4, min(10, len(self.living) // 8))  # leave patients for the wards and theatre
        for n, patient in enumerate(self.pick_patients(total)):
            complaint, case_kind = ER_CASES[n % len(ER_CASES)]
            doctor = self.doctors[n % len(self.doctors)]
            visit = er.arrive(
                tenant=self.tenant,
                branch=self.branch,
                complaint=complaint,
                patient=patient,
                level=self.random.randint(1, 5),
                actor=nurse,
                arrival=self.random.choice(["walked", "carried", "ambulance"]),
                brought_by=f"{self.name()[0]} (relative)",
            )
            visits += 1
            if n == total - 1:  # still waiting to be seen
                continue
            er.see(visit, doctor=doctor, actor=doctor.user)
            er.add_note(visit, note="Seen, first aid given, pain relief.", actor=nurse)
            if n in (total - 3, total - 2):  # still on the board
                continue
            if case_kind and n < 3:
                er.set_mlc(visit, is_mlc=True, actor=doctor.user)
                case = er.save_case(
                    visit,
                    actor=doctor.user,
                    kind=case_kind,
                    happened_at=self.now - timedelta(hours=3),
                    happened_where="Mirpur road",
                    told_by="Brother",
                    account=complaint,
                    injuries="Cut 3 cm over the forehead, bruise on the left arm.",
                    opinion="Simple injury, not dangerous to life.",
                    police_station="Mirpur Model Thana",
                    informed_at=self.now - timedelta(hours=2),
                )
                er.sign_case(case, doctor=doctor, actor=doctor.user)
            if n == total - 4:
                er.leave(
                    visit, disposition="referred", note="Referred to the cardiac centre.", actor=doctor.user
                )
            else:
                er.leave(visit, disposition="discharged", note="Better, sent home.", actor=doctor.user)
            back = timedelta(days=self.random.randint(1, 25), hours=self.random.randint(0, 8))
            visit = EmergencyVisit.objects.get(pk=visit.pk)
            EmergencyVisit.objects.filter(pk=visit.pk).update(
                arrived_at=visit.arrived_at - back,
                seen_at=(visit.seen_at - back) if visit.seen_at else None,
            )
        return f"{visits} visits"

    # ---------------------------------------------------------------- inpatients

    def inpatients(self):
        from apps.billing import cash
        from apps.ipd import billing as ipd_billing
        from apps.ipd import leaving, ward
        from apps.ipd import services as ipd
        from apps.ipd.models import Admission, BedStay, MedicationOrder

        beds = list(ipd.free_beds(self.branch))
        nurse = self.someone("Nurse")
        cashier = self.someone("Cashier")
        medicines = self.medicines()
        admitted = []

        def bed_for(patient):
            wards = {"male": ("GMW", "CAB", "ICU"), "female": ("GFW", "CAB", "ICU")}.get(
                patient.gender, ("CAB",)
            )
            for code in wards:
                for bed in beds:
                    if bed.room.ward.code == code:
                        beds.remove(bed)
                        return bed
            return None

        for n, patient in enumerate(self.pick_patients(max(5, min(12, len(self.living) // 6)))):
            bed = bed_for(patient)
            if bed is None:
                continue
            reason, diagnosis = ADMIT_REASONS[n % len(ADMIT_REASONS)]
            doctor = self.doctors[n % len(self.doctors)]
            days = self.random.randint(1, 6)
            admission = ipd.admit(
                tenant=self.tenant,
                patient=patient,
                branch=self.branch,
                bed=bed,
                consultant=doctor,
                reason=reason,
                actor=self.someone("Receptionist"),
                admitted_at=self.now - timedelta(days=days, hours=2),
                provisional_diagnosis=diagnosis,
                guardian_name=self.name()[0],
                guardian_relation="Son",
                guardian_phone=f"+88018{self.random.randint(10000000, 99999999)}",
            )
            BedStay.objects.filter(admission=admission).update(started_at=admission.admitted_at)
            ward.add_round(
                admission,
                doctor=doctor,
                note="Feeling better than yesterday. Eating a little.",
                plan="Continue the same treatment. Repeat blood tests tomorrow.",
                actor=doctor.user,
            )
            ward.add_nursing_note(
                admission, note="Slept well. Took medicines on time.", shift="night", actor=nurse
            )
            ward.add_vitals(
                admission,
                actor=nurse,
                systolic=self.random.randint(110, 140),
                diastolic=self.random.randint(70, 90),
                pulse=self.random.randint(70, 96),
                temperature=D("98.8"),
            )
            ward.order_diet(
                admission, kind=self.random.choice(["normal", "soft", "diabetic"]), actor=doctor.user
            )
            for medicine in self.random.sample(medicines, min(2, len(medicines))):
                order = ward.order_medicine(
                    admission,
                    doctor=doctor,
                    dose="1 tablet",
                    medicine=medicine,
                    route="oral",
                    kind="regular",
                    times="08:00, 14:00, 20:00",
                    actor=doctor.user,
                )
                MedicationOrder.objects.filter(pk=order.pk).update(started_at=admission.admitted_at)
                order.refresh_from_db()
                due = [
                    moment
                    for moment in order.due_times(self.today)
                    if moment <= self.now - timedelta(hours=2)
                ]
                for moment in due:
                    ward.record_dose(order, status="given", due_at=moment, actor=nurse)
            admitted.append((admission, doctor))
            self.admitted.add(patient.pk)

        # Two go home, one dies: the discharge and death registers have entries.
        released = deaths = 0
        for admission, doctor in admitted[:2]:
            leaving.save_summary(
                admission,
                actor=doctor.user,
                final_diagnosis=admission.provisional_diagnosis or "As above",
                course="Treated with IV fluids and antibiotics. Improved steadily.",
                condition="Stable, walking, eating well.",
                advice="Take the medicines for 7 days. Come back if the fever returns.",
                follow_up_on=self.today + timedelta(days=7),
                medicines=[
                    {
                        "written_as": "Napa 500 mg",
                        "dose": "1 tablet",
                        "frequency": "1+1+1",
                        "duration": "5 days",
                    }
                ],
            )
            leaving.sign_summary(admission, doctor=doctor, actor=doctor.user)
            leaving.order_discharge(admission, outcome="improved", actor=doctor.user)
            released += self._settle_and_release(admission, cashier, cash, ipd_billing, leaving)
        if len(admitted) > 2:
            admission, doctor = admitted[2]
            leaving.record_death(
                patient=admission.patient,
                certified_by=doctor,
                died_at=self.now - timedelta(hours=1),
                immediate_cause="Cardio-respiratory failure",
                antecedent_cause=admission.provisional_diagnosis or "",
                admission=admission,
                actor=doctor.user,
            )
            deaths += 1
            self.dead.add(admission.patient_id)
            self._settle_and_release(
                Admission.objects.get(pk=admission.pk), cashier, cash, ipd_billing, leaving
            )
        self.in_house = [(a, d) for a, d in admitted[3:]]
        return f"{len(admitted)} admitted, {released} discharged, {deaths} death recorded"

    def _settle_and_release(self, admission, cashier, cash, ipd_billing, leaving):
        """Close the stay's bill and let the patient go; a stay that cannot leave yet stays 'leaving'."""
        ipd_billing.finalise_bill(admission, actor=cashier)
        admission.refresh_from_db()
        bill = admission.bill if hasattr(admission, "bill") else None
        if bill is not None and bill.due > 0:
            self.shift_for(cashier)
            cash.take_payment(
                bill,
                [{"mode": self.mode("CASH"), "amount": bill.due, "reference": ""}],
                paid_by_name="Relative",
                actor=cashier,
            )
        admission.refresh_from_db()
        try:
            with transaction.atomic():
                ipd_billing.clear_bill(admission, note="Paid in full at the desk.", actor=cashier)
        except Exception:
            pass
        try:
            with transaction.atomic():
                leaving.release_patient(admission, actor=cashier)
            return 1
        except Exception:
            return 0

    # ------------------------------------------------------------------ theatre

    def theatre(self):
        from apps.ipd import ward
        from apps.theatre import services as ot
        from apps.theatre.models import ChecklistItem, Procedure, Surgery, Theatre

        procedures = [
            Procedure.objects.get_or_create(
                tenant=self.tenant, name=name, defaults={"minutes": minutes, "has_side": side}
            )[0]
            for name, minutes, side in PROCEDURES
        ]
        theatre = Theatre.objects.filter(branch=self.branch, is_active=True).order_by("pk").first()
        if theatre is None:
            theatre = Theatre.objects.create(tenant=self.tenant, branch=self.branch, name="Theatre 1")
        second = Theatre.objects.get_or_create(tenant=self.tenant, branch=self.branch, name="Theatre 2")[0]
        nurse = self.someone("Nurse", 1)
        surgeons = self.doctors
        made = done = 0

        def ask(patient, n, **extra):
            procedure = procedures[n % len(procedures)]
            return ot.request_surgery(
                tenant=self.tenant,
                branch=self.branch,
                patient=patient,
                procedure=procedure,
                surgeon=surgeons[n % len(surgeons)],
                diagnosis=ADMIT_REASONS[n % len(ADMIT_REASONS)][1],
                actor=surgeons[n % len(surgeons)].user,
                side="right" if procedure.has_side else "",
                anaesthesia=self.random.choice(["general", "spinal"]),
                asa_grade=self.random.randint(1, 3),
                **extra,
            )

        def team(n):
            anaesthetist = surgeons[(n + 1) % len(surgeons)].user
            return (
                [(anaesthetist, "anaesthetist"), (nurse, "scrub")]
                if len(surgeons) > 1
                else [(nurse, "scrub")]
            )

        # Done today, for patients already on the ward.
        for n, (admission, _doctor) in enumerate(getattr(self, "in_house", [])[:2]):
            surgery = ask(admission.patient, n)
            made += 1
            ot.book(
                surgery, theatre=[theatre, second][n], starts_at=self.now + timedelta(minutes=5), team=team(n)
            )
            consent = ward.prepare_consent(
                admission,
                title=f"Consent for {surgery.procedure.name}",
                body="The operation, its risks and the other choices were explained in Bangla.",
                actor=surgery.surgeon.user,
            )
            ward.answer_consent(
                consent, signed_by_name=admission.guardian_name or "Relative", witness_name="Staff nurse"
            )
            ot.attach_consent(surgery, consent=consent, actor=surgery.surgeon.user)
            for stage in ("pre_op", "sign_in"):
                ticked = list(ChecklistItem.objects.active().filter(stage=stage).values_list("pk", flat=True))
                ot.record_check(surgery, stage, ticked=ticked, actor=nurse)
            ot.start(surgery, actor=surgery.surgeon.user)
            for stage in ("time_out", "sign_out"):
                ticked = list(ChecklistItem.objects.active().filter(stage=stage).values_list("pk", flat=True))
                ot.record_check(surgery, stage, ticked=ticked, actor=nurse)
            ot.finish(surgery, actor=surgery.surgeon.user)
            ot.save_note(
                surgery,
                actor=surgery.surgeon.user,
                diagnosis_after=surgery.diagnosis,
                done=surgery.procedure.name,
                findings="As expected. No other problem found.",
                technique="Standard technique. Haemostasis secured. Closed in layers.",
                blood_loss_ml=self.random.choice([50, 100, 150]),
                orders="Nil by mouth for 6 hours, then liquids. Pain relief. Check the wound tomorrow.",
            )
            ot.sign_note(surgery, doctor=surgery.surgeon, actor=surgery.surgeon.user)
            done += 1
        # Booked for the coming days, and some still waiting for a date.
        start = (self.now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        for n, patient in enumerate(self.pick_patients(5, fresh=False)):
            surgery = ask(patient, n + 2, urgency="elective")
            made += 1
            if n < 3:
                ot.book(
                    surgery, theatre=theatre, starts_at=start + timedelta(days=n, hours=n), team=team(n + 2)
                )
        return (
            f"{made} operations ({done} done today, {Surgery.objects.filter(status='booked').count()} booked)"
        )

    # --------------------------------------------------------------- blood bank

    def blood_bank(self):
        from apps.bloodbank import bank
        from apps.bloodbank.models import BloodComponent, BloodUnit, Camp, CrossMatch, Donor

        technician = self.someone("Lab Technician")
        components = {c.code: c for c in BloodComponent.objects.all()}
        Camp.objects.create(
            tenant=self.tenant,
            branch=self.branch,
            name="Victory Day blood drive",
            place="Dhaka University TSC",
            on_date=self.today + timedelta(days=10),
            organiser="Sandhani",
            contact="01711000000",
            target=80,
            created_by=self.admin,
        )
        Camp.objects.create(
            tenant=self.tenant,
            branch=self.branch,
            name="Office donation day",
            place="Hospital lobby",
            on_date=self.today - timedelta(days=20),
            organiser="Hospital staff club",
            target=30,
            created_by=self.admin,
        )
        donors = []
        for n, group in enumerate(DONOR_GROUPS):
            full_name, gender = self.name()
            donor = Donor(
                tenant=self.tenant,
                full_name=full_name,
                gender=gender,
                date_of_birth=self.today - timedelta(days=365 * self.random.randint(20, 45) + n),
                phone=f"+88019{self.random.randint(10000000, 99999999)}",
                blood_group=group,
                address="Dhaka",
            )
            bank.register_donor(donor, actor=technician)
            donors.append(donor)
        given = 0
        for n, donor in enumerate(donors[:9]):
            donation = bank.take_donation(
                donor,
                branch=self.branch,
                weight=D(self.random.randint(55, 80)),
                haemoglobin=D("13.5"),
                actor=technician,
                blood_pressure="120/80",
            )
            bank.screen(
                donation,
                blood_group=donor.blood_group,
                actor=technician,
                hiv="clear",
                hbsag="clear",
                hcv="clear",
                syphilis="clear",
                malaria="clear",
            )
            if n % 3 == 2 or "PRBC" not in components:
                bank.separate(donation, parts=[(components["WB"], 450)], actor=technician)
            else:
                parts = [(components["PRBC"], 250), (components["FFP"], 200)]
                bank.separate(donation, parts=parts, actor=technician)
            given += 1
        requests = issued = 0
        for n, patient in enumerate(self.pick_patients(4, fresh=False)):
            component = components.get("PRBC") or components["WB"]
            request = bank.ask(
                patient=patient,
                branch=self.branch,
                component=component,
                units=1,
                reason="Low haemoglobin before operation." if n else "Bleeding after delivery.",
                actor=self.doctors[n % len(self.doctors)].user,
                urgency="urgent" if n else "emergency",
            )
            requests += 1
            unit = BloodUnit.objects.filter(component=component, status="available").order_by("pk").first()
            if unit is None or n == 3:
                continue
            group = (
                patient.blood_group if patient.blood_group not in ("", None, "unknown") else unit.blood_group
            )
            unit = BloodUnit.objects.filter(
                component=component, status="available", blood_group=group
            ).first()
            if unit is None:
                continue
            bank.record_group(request, blood_group=group, actor=technician)
            bank.cross_match(request, unit=unit, compatible=True, actor=technician)
            if n < 2:
                match = CrossMatch.objects.filter(request=request).order_by("-pk").first()
                bank.issue(request, taken_by="Ward nurse", match=match, actor=technician)
                issued += 1
        return f"{len(donors)} donors, {given} donations, {requests} requests, {issued} issued, 2 camps"

    # ---------------------------------------------------------------- ambulance

    def ambulance(self):
        from apps.ambulance import fleet
        from apps.ambulance.models import Ambulance, Driver, Trip, TripKind

        drivers = [
            Driver.objects.create(
                tenant=self.tenant,
                name=name,
                phone=f"+88017{self.random.randint(10000000, 99999999)}",
                licence_no=f"DK-{self.random.randint(100000, 999999)}",
                licence_until=self.today + timedelta(days=700),
            )
            for name in ("Abdul Karim", "Mizanur Rahman")
        ]
        vehicles = [
            Ambulance.objects.create(
                tenant=self.tenant,
                branch=self.branch,
                name=name,
                plate=plate,
                kind=kind,
                driver=driver,
                odometer=odometer,
                base_fee=D(fee),
                included_km=10,
                per_km=D("40"),
                waiting_per_hour=D("200"),
                fitness_until=self.today + timedelta(days=200),
                tax_until=self.today + timedelta(days=150),
                insurance_until=self.today + timedelta(days=300),
            )
            for (name, plate, kind, odometer, fee), driver in zip(
                [
                    ("AMB-1", "Dhaka Metro Cha 11-2233", "basic", 42150, "1500"),
                    ("AMB-2", "Dhaka Metro Cha 14-5566", "icu", 18800, "4000"),
                ],
                drivers,
                strict=True,
            )
        ]
        places = ["Mirpur 10", "Uttara sector 7", "Dhanmondi 27", "Gazipur", "Savar", "Mohammadpur"]
        trips = 0
        for n, patient in enumerate(self.pick_patients(8, fresh=False)):
            vehicle = vehicles[n % 2]
            vehicle.refresh_from_db()
            trip = Trip(
                tenant=self.tenant,
                branch=self.branch,
                kind=self.random.choice([TripKind.PICKUP, TripKind.HOME, TripKind.TRANSFER]),
                caller=self.name()[0],
                caller_phone=f"+88018{self.random.randint(10000000, 99999999)}",
                from_place=places[n % len(places)],
                to_place="The hospital",
                wanted_at=self.now,
                minutes=60,
                ambulance=vehicle,
                patient=patient,
            )
            fleet.book(trip, actor=self.someone("Receptionist"))
            trips += 1
            if n == 7:  # one booked for later, not sent yet
                Trip.objects.filter(pk=trip.pk).update(wanted_at=self.now + timedelta(days=1, hours=2))
                continue
            fleet.send(
                trip, ambulance=vehicle, driver=vehicle.driver, km_out=vehicle.odometer, actor=self.admin
            )
            fleet.finish(trip, km_in=vehicle.odometer + self.random.randint(8, 45), actor=self.admin)
            back = timedelta(days=self.random.randint(1, 25))
            trip = Trip.objects.get(pk=trip.pk)
            Trip.objects.filter(pk=trip.pk).update(
                wanted_at=trip.wanted_at - back,
                sent_at=(trip.sent_at - back) if trip.sent_at else None,
                back_at=(trip.back_at - back) if trip.back_at else None,
            )
        for vehicle in vehicles:
            vehicle.refresh_from_db()
            fleet.add_fuel(
                vehicle,
                odometer=vehicle.odometer,
                filled_on=self.today - timedelta(days=3),
                actor=self.admin,
                litres=D("40"),
                amount=D("4400"),
                driver=vehicle.driver,
                receipt_no=f"F{self.random.randint(1000, 9999)}",
            )
        return f"2 vehicles, 2 drivers, {trips} trips"

    # ----------------------------------------------------------------- pharmacy

    def pharmacy_more(self):
        from apps.billing import cash
        from apps.pharmacy import buying, customers, shelf
        from apps.pharmacy.models import Batch, Customer, Store, Supplier
        from apps.pharmacy.selling import sell

        store = Store.objects.filter(sells=True).order_by("pk").first()
        if store is None:
            return "no selling store"
        pharmacist = self.someone("Pharmacist")
        shift = self.shift_for(pharmacist)
        cash_mode = self.mode("CASH")
        people = []
        for n in range(6):
            full_name, _gender = self.name()
            people.append(
                Customer.objects.create(
                    tenant=self.tenant,
                    name=full_name,
                    phone=f"+88016{self.random.randint(10000000, 99999999)}",
                    address="Dhaka",
                    credit_limit=D("5000") if n < 3 else D("0"),
                    discount_percent=D("5") if n % 2 else D("0"),
                )
            )
        in_stock = list(
            Batch.objects.filter(levels__store=store, levels__quantity__gt=50)
            .select_related("medicine")
            .order_by("pk")
            .distinct()[:10]
        )
        if not in_stock:
            return "no stock to sell"
        sales = 0
        for n in range(18):
            chosen = self.random.sample(in_stock, self.random.randint(1, min(3, len(in_stock))))
            lines = [{"medicine": b.medicine, "quantity": self.random.choice([4, 6, 10, 14])} for b in chosen]
            who = {"customer": people[n % len(people)]} if n % 3 == 0 else {"customer_name": self.name()[0]}
            sell(store, lines, mode=cash_mode, shift=shift, actor=pharmacist, **who)
            sales += 1
        quotes = 0
        for n in range(3):
            b = in_stock[n % len(in_stock)]
            customers.quote(
                store,
                {
                    "lines": [{"medicine": b.medicine.pk, "count": 20, "sold_as": "piece"}],
                    "days": 7,
                    "customer_name": self.name()[0],
                    "customer_phone": f"+88015{self.random.randint(10000000, 99999999)}",
                },
                actor=pharmacist,
            )
            quotes += 1
        supplier = Supplier.objects.order_by("pk").first() or Supplier.objects.create(
            tenant=self.tenant, name="Square Pharmaceuticals", credit_days=30
        )
        Supplier.objects.get_or_create(
            tenant=self.tenant, name="Beximco Pharma", defaults={"credit_days": 45}
        )
        order_lines = [
            {"medicine": b.medicine, "packs": 10, "pack_size": 10, "pack_cost": D("50")} for b in in_stock[:4]
        ]
        order = buying.save_order(
            supplier=supplier,
            store=store,
            lines=order_lines,
            expected_on=self.today + timedelta(days=2),
            actor=pharmacist,
        )
        buying.send_order(order, actor=pharmacist)
        receipt, _warnings = buying.receive_goods(
            order=order,
            store=store,
            supplier=supplier,
            challan_no=f"CH-{self.random.randint(1000, 9999)}",
            lines=[
                {
                    "medicine": line.medicine,
                    "batch_no": f"NB{self.random.randint(1000, 9999)}",
                    "expires_on": self.today + timedelta(days=500),
                    "packs": line.packs,
                    "pack_size": line.pack_size,
                    "pack_cost": line.pack_cost,
                    "sale_price": D("8"),
                    "order_line": line,
                }
                for line in order.lines.all()
            ],
            actor=pharmacist,
        )
        invoice = buying.enter_invoice(
            supplier=supplier,
            invoice_no=f"INV-{self.random.randint(10000, 99999)}",
            invoice_date=self.today,
            amount=sum((line["packs"] * line["pack_cost"] for line in order_lines), D("0")),
            receipts=[receipt],
            due_on=self.today + timedelta(days=30),
            actor=pharmacist,
        )
        buying.pay_invoice(
            invoice, amount=D("1000"), mode=self.mode("BANK"), reference="DEMO-TT-1001", actor=self.admin
        )
        waiting = buying.save_order(
            supplier=supplier,
            store=store,
            lines=[{"medicine": in_stock[-1].medicine, "packs": 20, "pack_size": 10, "pack_cost": D("30")}],
            expected_on=self.today + timedelta(days=5),
            actor=pharmacist,
        )
        buying.send_order(waiting, actor=pharmacist)
        count = shelf.start_count(store, note="Monthly count", actor=pharmacist)
        figures = {line.pk: line.expected for line in count.lines.all()}
        if figures:
            first = next(iter(figures))
            figures[first] = max(figures[first] - 2, 0)
            shelf.keep_counts(count, figures)
            shelf.post_count(count, actor=pharmacist)
        cash.shift_figures(shift)
        return (
            f"{sales} sales, {len(people)} customers, {quotes} quotations, 2 orders, 1 supplier bill, 1 count"
        )

    # ------------------------------------------------------------------ billing

    def billing_more(self):
        from apps.billing import cash, charges, claims, ledger
        from apps.billing.models import LineKind, Package, PackageItem
        from apps.masters.models import Payer, PayerKind, Service, ServiceCategory
        from apps.patients.models import PatientInsurance

        cashier = self.someone("Cashier")
        self.shift_for(cashier)
        cash_mode = self.mode("CASH")
        # Consultation fees on bills: this is what earns the doctors their commission.
        billed = 0
        for patient in self.living:
            if billed >= 10:
                break
            keys = [c.key for c in charges.unbilled_for(patient)]
            if not keys:
                continue
            bill = ledger.open_bill(patient, branch=self.branch, actor=cashier)
            bill = ledger.add_charges(bill, keys[:2], actor=cashier)
            bill = ledger.issue(bill, actor=cashier)
            if bill.due > 0:
                cash.take_payment(
                    bill, [{"mode": cash_mode, "amount": bill.due, "reference": ""}], actor=cashier
                )
            billed += 1
        # Money held for a patient, part of it given back.
        refunds = 0
        for n, patient in enumerate(self.pick_patients(2, fresh=False)):
            deposit = cash.take_deposit(
                patient,
                [{"mode": cash_mode, "amount": D("5000"), "reference": ""}],
                branch=self.branch,
                paid_by_name="Relative",
                actor=cashier,
            )
            refund = cash.ask_refund(
                deposit=deposit, amount=D("1500"), reason="Treatment cost less.", actor=cashier
            )
            refunds += 1
            if n == 0 and cashier != self.admin:  # whoever asks may not approve it too
                cash.decide_refund(refund, approve=True, actor=self.admin)
                cash.pay_refund(refund, mode=cash_mode, paid_to="Relative", actor=cashier)
        # A credit note on an issued bill.
        from apps.billing.models import Bill

        notes = 0
        for bill in Bill.objects.filter(status="issued").order_by("-pk")[:2]:
            line = bill.lines.order_by("pk").first()
            if line is not None and line.left_to_credit > 0:
                amount = min(line.left_to_credit, D("100"))
                ledger.credit(
                    bill, {line.pk: amount}, reason="Discount promised at the desk.", actor=self.admin
                )
                notes += 1
        # Insurers, policies and claims.
        payers = [
            Payer.objects.get_or_create(
                tenant=self.tenant,
                code=code,
                defaults={"name": name, "kind": kind, "credit_days": 30, "phone": "+8809610000000"},
            )[0]
            for code, name, kind in (
                ("GRN", "Green Delta Insurance", PayerKind.INSURER),
                ("MET", "MetLife Bangladesh", PayerKind.INSURER),
                ("BRAC", "BRAC staff health scheme", PayerKind.CORPORATE),
            )
        ]
        services = list(
            Service.objects.filter(base_price__gt=0)
            .exclude(category__kind="package")
            .exclude(code__startswith="ACC-")
            .order_by("pk")[:10]
        )
        claimed = 0
        for n, patient in enumerate(self.pick_patients(4, fresh=False)):
            payer = payers[n % len(payers)]
            policy = PatientInsurance.objects.create(
                tenant=self.tenant,
                patient=patient,
                payer=payer,
                provider=payer.name,
                policy_no=f"{payer.code}-{self.random.randint(100000, 999999)}",
                holder_name=patient.full_name,
                valid_from=self.today - timedelta(days=200),
                valid_to=self.today + timedelta(days=165),
                copay_percent=D("10"),
            )
            bill = ledger.open_bill(patient, branch=self.branch, actor=cashier)
            for service in self.random.sample(services, min(2, len(services))):
                bill = ledger.add_service(bill, service=service, actor=cashier)
            claim = claims.open_claim(policy, bill=bill, actor=cashier)
            bill = ledger.issue(bill, actor=cashier)
            bill.refresh_from_db()
            if bill.due > 0:
                cash.take_payment(
                    bill, [{"mode": cash_mode, "amount": bill.due, "reference": ""}], actor=cashier
                )
            claim.refresh_from_db()
            if n < 3:
                claims.submit(claim, reference=f"CLM-{self.random.randint(1000, 9999)}", actor=self.admin)
            if n == 0:
                claim.refresh_from_db()
                claims.settle(
                    payer,
                    {claim.pk: claim.claimed},
                    mode=self.mode("BANK"),
                    reference="DEMO-EFT-2201",
                    actor=self.admin,
                )
            claimed += 1
        # Packages.
        category = ServiceCategory.objects.filter(kind="package").first()
        packages = 0
        if category is not None:
            for name, price, note in (
                ("Normal delivery package", "18000", "Two nights, the delivery and the baby's first check."),
                (
                    "Health check-up (basic)",
                    "3500",
                    "Blood count, sugar, lipids, urine, ECG and a doctor's visit.",
                ),
            ):
                service = Service.objects.get_or_create(
                    tenant=self.tenant,
                    code=f"PKG-{packages + 1}",
                    defaults={"name": name, "category": category, "base_price": D(price)},
                )[0]
                package, fresh = Package.objects.get_or_create(
                    tenant=self.tenant, service=service, defaults={"note": note}
                )
                if not fresh:
                    continue
                PackageItem.objects.create(
                    tenant=self.tenant, package=package, kind=LineKind.LAB, max_amount=D("3000")
                )
                packages += 1
        return f"{billed} consultation bills, {refunds} refunds, {notes} credit notes, {claimed} claims, {packages} packages"

    # -------------------------------------------------------------- store/assets

    def store(self):
        from apps.inventory import assets, stock
        from apps.inventory.models import (
            Asset,
            AssetCategory,
            Item,
            ItemCategory,
            ItemLevel,
            ServiceContract,
            Storeroom,
        )
        from apps.masters.models import Department
        from apps.pharmacy.models import Supplier

        stock.ensure_default_storeroom(self.tenant, self.branch)
        store = Storeroom.objects.filter(branch=self.branch).order_by("pk").first()
        keeper = self.someone("Inventory Manager")
        categories = {c.code: c for c in ItemCategory.objects.all()}
        items = []
        for code, name, item_code in STORE_ITEMS:
            category = categories.get(code) or next(iter(categories.values()))
            item = Item.objects.create(tenant=self.tenant, category=category, name=name, code=item_code)
            stock.add_opening_stock(
                store,
                item=item,
                units=self.random.randint(40, 200),
                unit_cost=D(self.random.randint(20, 400)),
            )
            items.append(item)
        supplier = Supplier.objects.get_or_create(
            tenant=self.tenant, name="Rahman Traders", defaults={"credit_days": 15}
        )[0]
        stock.receive(
            store,
            [{"item": item, "quantity": 20, "amount": D("2000")} for item in items[:3]],
            supplier=supplier,
            challan_no=f"RT-{self.random.randint(100, 999)}",
            actor=keeper,
        )
        departments = list(Department.objects.filter(branch=self.branch).order_by("pk"))
        nurse = self.someone("Nurse")
        asked = 0
        for n, department in enumerate(departments[:3]):
            requisition = stock.ask(
                store=store,
                department=department,
                lines=[(item, 5) for item in self.random.sample(items, 2)],
                reason="Monthly ward supply.",
                actor=nurse,
            )
            asked += 1
            if n == 2:
                continue  # waiting for the store
            stock.decide(requisition, approve=True, actor=keeper if keeper != nurse else self.admin)
            requisition.refresh_from_db()
            stock.issue(
                requisition,
                quantities={line.pk: line.approved or line.asked for line in requisition.lines.all()},
                received_by_name=nurse.full_name,
                actor=keeper,
            )
        count = stock.start_count(store, note="Quarterly count", actor=keeper)
        on_hand = dict(ItemLevel.objects.filter(store=store).values_list("item_id", "quantity"))
        figures = {line.pk: (on_hand.get(line.item_id, 0), "") for line in count.lines.all()}
        if figures:
            first = next(iter(figures))
            figures[first] = (max(figures[first][0] - 1, 0), "One torn, thrown away.")
            stock.record_count(count, figures=figures, actor=keeper)
            stock.close_count(count, actor=keeper)
        asset_categories = list(AssetCategory.objects.all().order_by("pk"))
        registered = []
        for n, (name, make, cost) in enumerate(ASSETS):
            category = asset_categories[n % len(asset_categories)]
            asset = Asset(
                tenant=self.tenant,
                branch=self.branch,
                category=category,
                name=name,
                make=make,
                serial_no=f"SN{self.random.randint(100000, 999999)}",
                department=departments[n % len(departments)] if departments else None,
                place="Ground floor",
                supplier=supplier,
                cost=D(cost),
                bought_on=self.today - timedelta(days=self.random.randint(100, 1200)),
                method=category.method,
                life_years=category.life_years,
                rate=category.rate,
            )
            assets.register_asset(asset, actor=keeper)
            registered.append(asset)
        job = assets.report_job(registered[2], kind="breakdown", problem="Screen flickers.", actor=nurse)
        assets.finish_job(job, work_done="Cable changed.", done_by_name="Biomedical team", cost=D("1500"))
        assets.report_job(
            registered[4], kind="breakdown", problem="Not cooling.", stops_use=True, actor=nurse
        )
        assets.report_job(registered[0], kind="service", problem="Six-monthly service due.", actor=keeper)
        contract = ServiceContract.objects.create(
            tenant=self.tenant,
            supplier=supplier,
            contract_no="AMC-2026-01",
            starts_on=self.today - timedelta(days=60),
            ends_on=self.today + timedelta(days=305),
            cost=D("120000"),
            includes_parts=True,
            visits=4,
            phone="+8801711000000",
            added_by=self.admin,
        )
        contract.assets.set(registered[:2])
        return f"{len(items)} items, {asked} requisitions, 1 count, {len(registered)} assets, 3 repair jobs, 1 contract"

    # ------------------------------------------------------------------- roster

    def roster(self):
        from apps.masters.models import Department, Shift
        from apps.staff.models import RosterEntry

        shifts = list(Shift.objects.all().order_by("pk"))
        ward = Department.objects.filter(branch=self.branch, code="MED").first()
        nurses = self.people_by_role.get("Nurse") or []
        made = 0
        for n, nurse in enumerate(nurses):
            for back in range(-14, 15):
                day = self.today + timedelta(days=back)
                if (day.toordinal() + n) % 7 == 0:
                    continue  # their day off
                RosterEntry.objects.get_or_create(
                    tenant=self.tenant,
                    user=nurse,
                    on_date=day,
                    shift=shifts[(n + back // 7) % len(shifts)],
                    defaults={"branch": self.branch, "department": ward},
                )
                made += 1
        return f"{made} shifts for {len(nurses)} nurses"

    # ----------------------------------------------------------------------- HR

    def hr(self):
        from apps.hrm import payroll, people, timekeeping
        from apps.hrm.models import Attendance, Employee, LeaveType, SalaryStructure
        from apps.masters.models import Department, Designation, Shift

        structure = SalaryStructure.objects.order_by("pk").first()
        morning = Shift.objects.filter(code="AM").first() or Shift.objects.order_by("pk").first()
        departments = {d.code: d for d in Department.objects.filter(branch=self.branch)}
        designations = list(Designation.objects.all().order_by("pk"))
        which = {
            "Doctor": "MED",
            "Nurse": "MED",
            "Receptionist": "OPD",
            "Cashier": "ADMIN",
            "Lab Technician": "LAB",
            "Pharmacist": "PHAR",
            "Accountant": "ADMIN",
            "Radiographer": "RAD",
            "HR": "ADMIN",
            "Inventory Manager": "ADMIN",
        }
        hr_person = self.someone("HR")
        decider = self.admin  # never a demo employee, so nobody signs off their own records
        joined = self.today - timedelta(days=200)
        staff = []
        for role, users in self.people_by_role.items():
            for user in users[:3]:
                if user == self.admin or user.pk in {u.pk for u, _ in staff}:
                    continue
                staff.append((user, role))
        employees = []
        for n, (user, role) in enumerate(staff[:16]):
            first = user.full_name.replace("Dr. ", "").split()[0]
            from apps.tenants.management.commands.seed_demo import FIRST_F

            employee = Employee(
                tenant=self.tenant,
                branch=self.branch,
                user=user,
                full_name=user.full_name,
                gender="female" if first in FIRST_F else "male",
                phone=f"+88017{self.random.randint(10000000, 99999999)}",
                joined_on=joined,
                department=departments.get(which.get(role, "ADMIN")),
                designation=designations[n % len(designations)] if designations else None,
                shift=morning,
                weekly_off=4,
                date_of_birth=self.today - timedelta(days=365 * self.random.randint(24, 50)),
            )
            people.hire(employee, actor=self.admin)
            payroll.set_salary(
                employee,
                structure=structure,
                starts_on=joined,
                basic=D(self.random.choice(["18000", "22000", "30000", "45000", "60000"])),
                actor=self.admin if employee.user != self.admin else None,
            )
            employees.append(employee)
        # Attendance from the start of last month until yesterday.
        first_of_this = self.today.replace(day=1)
        last_month = (first_of_this - timedelta(days=1)).replace(day=1)
        casual = LeaveType.objects.filter(code="CL").first()
        marked = 0
        on_leave = {}
        if casual is not None:
            for n, employee in enumerate(employees[:3]):
                day = last_month + timedelta(days=9 + n)
                while day.weekday() == 4:
                    day += timedelta(days=1)
                application = people.apply_for_leave(
                    employee,
                    leave_type=casual,
                    from_date=day,
                    reason="Family programme.",
                    actor=employee.user,
                )
                people.decide_leave(application, approve=True, actor=decider)
                on_leave[employee.pk] = day
        day = last_month
        while day < self.today:
            if day.weekday() != 4:
                for employee in employees:
                    if on_leave.get(employee.pk) == day:
                        continue
                    late = self.random.random() < 0.08
                    extra = self.random.random() < 0.1
                    timekeeping.mark(
                        employee,
                        day,
                        state="present",
                        came=time(7, self.random.randint(20, 50) if late else self.random.randint(0, 10)),
                        left=(
                            time(16, self.random.randint(30, 59))
                            if extra
                            else time(15, self.random.randint(0, 15))
                        ),
                        actor=decider,
                    )
                    marked += 1
            day += timedelta(days=1)
        settled = 0
        for row in Attendance.objects.filter(extra_minutes__gt=0, on_date__lt=first_of_this).order_by("pk")[
            :8
        ]:
            timekeeping.settle_overtime(row, minutes=row.extra_minutes, actor=decider)
            settled += 1
        if casual is not None and employees:
            ahead = self.today + timedelta(days=12)
            while ahead.weekday() == 4:
                ahead += timedelta(days=1)
            people.apply_for_leave(
                employees[-1],
                leave_type=casual,
                from_date=ahead,
                reason="Going home.",
                actor=employees[-1].user,
            )
        run = payroll.start_run(branch=self.branch, month=last_month, actor=hr_person)
        payroll.approve_run(run, actor=decider)
        slips = list(run.slips.values_list("pk", flat=True))
        payroll.pay(
            run,
            slips=slips,
            mode=self.mode("BANK"),
            reference="DEMO-SAL-01",
            paid_on=first_of_this,
            actor=self.admin,
        )
        if len(employees) > 2:
            loan = payroll.ask_for_loan(
                employees[1],
                kind="advance",
                amount=D("10000"),
                instalment=D("2000"),
                first_month=first_of_this,
                reason="Child's school admission.",
                actor=employees[1].user,
            )
            payroll.decide_loan(loan, approve=True, actor=decider)
            payroll.give_loan(loan, mode=self.mode("CASH"), actor=self.admin)
            payroll.ask_for_loan(
                employees[2],
                kind="loan",
                amount=D("30000"),
                instalment=D("3000"),
                first_month=first_of_this,
                reason="Repair of the family home.",
                actor=employees[2].user,
            )
        return (
            f"{len(employees)} employees, {marked} attendance days, {len(on_leave)} on leave, "
            f"{settled} overtime agreed, payroll for {last_month:%B} paid, 2 loans"
        )

    # ----------------------------------------------------------------- accounts

    def money(self):
        from apps.accounting import chart
        from apps.accounting.models import FundMove, MoneyEntry
        from apps.masters.models import DocumentSeries

        chart.ensure_chart()
        accountant = self.someone("Accountant")
        expense_heads = list(chart.headings("expense"))
        income_heads = list(chart.headings("income"))
        made = 0
        for n, (note, amount) in enumerate(EXPENSES):
            MoneyEntry(
                tenant=self.tenant,
                kind="expense",
                branch=self.branch,
                date=self.today - timedelta(days=2 + n * 3),
                account=expense_heads[n % len(expense_heads)],
                mode=self.mode("CASH" if n % 2 else "BANK"),
                amount=D(amount),
                reference="" if n % 2 else f"CHQ-{self.random.randint(100000, 999999)}",
                note=note,
                made_by=accountant,
                number=DocumentSeries.take("expense", tenant=self.tenant, branch=self.branch),
            ).save()
            made += 1
        for n, (note, amount) in enumerate((("Canteen rent", "20000"), ("Old X-ray films sold", "3200"))):
            MoneyEntry(
                tenant=self.tenant,
                kind="income",
                branch=self.branch,
                date=self.today - timedelta(days=5 + n * 7),
                account=income_heads[n % len(income_heads)],
                mode=self.mode("CASH"),
                amount=D(amount),
                note=note,
                made_by=accountant,
                number=DocumentSeries.take("income", tenant=self.tenant, branch=self.branch),
            ).save()
            made += 1
        moves = [
            ("transfer", "CASH", "BANK", "50000", "Cash banked."),
            ("transfer", "BKASH", "BANK", "12000", "bKash balance moved to the bank."),
            ("deposit", None, "BANK", "200000", "Owners put money in."),
        ]
        for n, (kind, src, dst, amount, note) in enumerate(moves):
            FundMove(
                tenant=self.tenant,
                kind=kind,
                branch=self.branch,
                date=self.today - timedelta(days=1 + n * 4),
                from_mode=self.mode(src) if src else None,
                to_mode=self.mode(dst) if dst else None,
                amount=D(amount),
                note=note,
                made_by=accountant,
                number=DocumentSeries.take("fund_move", tenant=self.tenant, branch=self.branch),
            ).save()
        return f"{made} expenses and income, {len(moves)} money moves"

    # ----------------------------------------------------------------- messages

    def messages(self):
        from apps.notifications.models import Channel, Message, MessageState

        name = self.tenant.name
        wording = {
            "appointment_booked": "Dear {p}, your appointment at {h} is booked for {d}. Please come 10 minutes early.",
            "appointment_reminder": "Reminder from {h}: {p}, you have an appointment tomorrow.",
            "report_ready": "Dear {p}, your test report is ready at {h}. Collect it from the lab counter.",
            "pharmacy_receipt": "Thank you for buying from {h} pharmacy, {p}.",
            "discharged": "{p}, we wish you a quick recovery. Your follow-up is in 7 days. - {h}",
        }
        made = 0
        for n, patient in enumerate(self.random.sample(self.living, min(25, len(self.living)))):
            event = list(wording)[n % len(wording)]
            sent = self.now - timedelta(days=self.random.randint(0, 20), hours=self.random.randint(0, 10))
            failed = n % 9 == 8
            Message.objects.create(
                tenant=self.tenant,
                event=event,
                channel=Channel.SMS,
                patient=patient,
                to=patient.phone or "+8801700000000",
                body=wording[event].format(p=patient.full_name, h=name, d=f"{sent:%d %b, %I:%M %p}"),
                state=MessageState.FAILED if failed else MessageState.SENT,
                send_at=sent,
                sent_at=None if failed else sent,
                tries=1,
                error="The number is switched off." if failed else "",
                reference="" if failed else f"DEMO-{self.random.randint(100000, 999999)}",
            )
            made += 1
        return f"{made} text messages (demo, nothing was sent)"

    # ------------------------------------------------------------------- online

    def online(self):
        from apps.notifications.channels import international
        from apps.portal import accounts
        from apps.portal.models import PortalAccount, Relation

        made = 0
        for patient in self.random.sample(self.living, min(5, len(self.living))):
            if not patient.phone:
                continue
            account = PortalAccount(
                tenant=self.tenant, full_name=patient.full_name, phone=international(patient.phone)
            )
            account.set_password(secrets.token_urlsafe(18))  # nobody knows it: a demo record, not a sign-in
            account.save()
            accounts.give_access(account, patient, Relation.SELF, actor=self.admin)
            made += 1
        return f"{made} patient accounts (they cannot sign in: nobody knows their passwords)"

    # ------------------------------------------------------------------ counters

    def close_counters(self):
        """Close the demo cashier's counter and check it, so 'All counters' shows a finished day too."""
        from apps.billing import cash
        from apps.billing.models import CashShift

        closed = 0
        for shift in CashShift.objects.filter(
            closed_at__isnull=True, user__email__iendswith=".demo"
        ).order_by("pk"):
            if shift.user.roles.filter(name="Pharmacist").exists():
                continue  # the pharmacy register stays open for the till
            figures = cash.shift_figures(shift)
            cash.close_shift(shift, counted=figures["expected"], handed_to="Accounts", actor=shift.user)
            if shift.user != self.admin:
                cash.check_shift(shift, actor=self.admin)
            closed += 1
        return closed
