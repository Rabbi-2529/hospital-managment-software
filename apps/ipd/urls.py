from django.urls import path

from . import views

app_name = "ipd"

#: Everything under one stay. Short names here, because there are a lot of them.
STAY = "<int:pk>/"

urlpatterns = [
    path("", views.AdmissionListView.as_view(), name="list"),
    path("data/", views.AdmissionTable.as_view(), name="data"),
    path("admit/", views.AdmitView.as_view(), name="admit"),
    path("board/", views.BoardView.as_view(), name="board"),
    path("board/beds/", views.BoardBedsView.as_view(), name="board_beds"),
    path("board/bed/<int:pk>/", views.BedActionView.as_view(), name="bed_action"),
    path("medicine-round/", views.MedicineRoundView.as_view(), name="medicine_round"),
    path("deaths/", views.DeathRegisterView.as_view(), name="death_register"),
    path("deaths/data/", views.DeathTable.as_view(), name="death_data"),
    path("deaths/<int:pk>/", views.DeathDetailView.as_view(), name="death_detail"),
    path("deaths/<int:pk>/certificate/", views.DeathPrintView.as_view(), name="death_print"),
    path(STAY, views.AdmissionDetailView.as_view(), name="detail"),
    path(STAY + "transfer/", views.TransferView.as_view(), name="transfer"),
    path(STAY + "consultant/", views.ConsultantView.as_view(), name="consultant"),
    path(STAY + "cancel/", views.CancelAdmissionView.as_view(), name="cancel"),
    path(STAY + "round/", views.RoundAddView.as_view(), name="round_add"),
    path(STAY + "nursing-note/", views.NursingNoteAddView.as_view(), name="note_add"),
    path(STAY + "vitals/", views.VitalsAddView.as_view(), name="vitals_add"),
    path(STAY + "fluid/", views.FluidAddView.as_view(), name="fluid_add"),
    path(STAY + "fluid/<int:entry_pk>/strike/", views.FluidStrikeView.as_view(), name="fluid_strike"),
    path(STAY + "medicine/", views.MedicineOrderView.as_view(), name="medicine_add"),
    path(STAY + "medicine/<int:order_pk>/stop/", views.MedicineStopView.as_view(), name="medicine_stop"),
    path(STAY + "medicine/<int:order_pk>/dose/", views.DoseRecordView.as_view(), name="dose"),
    path(STAY + "dose/<int:dose_pk>/strike/", views.DoseStrikeView.as_view(), name="dose_strike"),
    path(STAY + "diet/", views.DietAddView.as_view(), name="diet_add"),
    path(STAY + "consent/", views.ConsentAddView.as_view(), name="consent_add"),
    path(STAY + "consent/<int:consent_pk>/answer/", views.ConsentAnswerView.as_view(), name="consent_answer"),
    path(STAY + "consent/<int:consent_pk>/print/", views.ConsentPrintView.as_view(), name="consent_print"),
    path(STAY + "consent/<int:consent_pk>/scan/", views.ConsentScanView.as_view(), name="consent_scan"),
    path(STAY + "charge/", views.ChargeAddView.as_view(), name="charge_add"),
    path(STAY + "charge/<int:charge_pk>/void/", views.ChargeVoidView.as_view(), name="charge_void"),
    path(STAY + "bill/update/", views.ChargePostView.as_view(), name="charge_post"),
    path(STAY + "bill/close/", views.BillFinaliseView.as_view(), name="bill_finalise"),
    path(STAY + "bill/reopen/", views.BillReopenView.as_view(), name="bill_reopen"),
    path(STAY + "bill/clear/", views.BillClearView.as_view(), name="bill_clear"),
    path(STAY + "bill/print/", views.BillPrintView.as_view(), name="bill_print"),
    path(STAY + "summary/", views.SummaryEditView.as_view(), name="summary"),
    path(STAY + "summary/reopen/", views.SummaryReopenView.as_view(), name="summary_reopen"),
    path(STAY + "summary/print/", views.SummaryPrintView.as_view(), name="summary_print"),
    path(STAY + "discharge/", views.DischargeOrderView.as_view(), name="discharge"),
    path(STAY + "discharge/take-back/", views.DischargeTakeBackView.as_view(), name="discharge_undo"),
    path(STAY + "release/", views.ReleaseView.as_view(), name="release"),
    path(STAY + "gate-pass/", views.GatePassPrintView.as_view(), name="gate_pass"),
    path(STAY + "death/", views.DeathAddView.as_view(), name="death_add"),
]
