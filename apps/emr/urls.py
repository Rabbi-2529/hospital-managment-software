from django.urls import path

from . import views

app_name = "emr"

urlpatterns = [
    path("", views.ConsultationListView.as_view(), name="list"),
    path("data/", views.ConsultationTable.as_view(), name="data"),
    path("clinic/", views.MyClinicView.as_view(), name="clinic"),
    path("start/", views.StartView.as_view(), name="start"),
    path("favourites/", views.FavouritesView.as_view(), name="favourites"),
    path("note-templates/", views.NoteTemplateView.as_view(), name="note_templates"),
    path("template/<int:pk>/", views.TemplateApplyView.as_view(), name="template_apply"),
    path("vitals/add/", views.VitalsAddView.as_view(), name="vitals_add"),
    path("vitals/<int:patient_pk>/trend/", views.VitalsTrendView.as_view(), name="vitals_trend"),
    path("prescription/<int:pk>/print/", views.PrescriptionPrintView.as_view(), name="prescription_print"),
    path("certificate/<int:pk>/print/", views.CertificatePrintView.as_view(), name="certificate_print"),
    path("<int:pk>/", views.ConsultationDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", views.ConsultationEditView.as_view(), name="edit"),
    path("<int:pk>/amend/", views.AmendView.as_view(), name="amend"),
    path("<int:pk>/print/", views.ConsultationPrintView.as_view(), name="print"),
    path("<int:pk>/vitals/", views.VitalsAddView.as_view(), name="vitals_for"),
    path("<int:pk>/attach/", views.AttachmentAddView.as_view(), name="attach"),
    path("<int:pk>/certificate/", views.CertificateAddView.as_view(), name="certificate_add"),
    path("<int:pk>/save-template/", views.TemplateSaveView.as_view(), name="template_save"),
    path("<int:pk>/order-lab/", views.OrderLabView.as_view(), name="order_lab"),
    path("<int:pk>/order-imaging/", views.OrderImagingView.as_view(), name="order_imaging"),
    path("investigation-options/", views.InvestigationOptionsView.as_view(), name="investigation_options"),
]
