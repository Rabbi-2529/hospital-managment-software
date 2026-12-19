from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("stock/", views.StockListView.as_view(), name="stock"),
    path("stock/data/", views.StockTable.as_view(), name="stock_data"),
    path("stock/opening/", views.OpeningView.as_view(), name="opening"),
    path("stock/<int:pk>/", views.CardView.as_view(), name="card"),
    path("stock/<int:pk>/labels/", views.ItemLabelView.as_view(), name="item_labels"),
    path("deliveries/", views.ReceiptListView.as_view(), name="receipts"),
    path("deliveries/data/", views.ReceiptTable.as_view(), name="receipts_data"),
    path("deliveries/new/", views.ReceiptAddView.as_view(), name="receipt_add"),
    path("deliveries/<int:pk>/", views.ReceiptDetailView.as_view(), name="receipt"),
    path("requisitions/", views.RequisitionListView.as_view(), name="requisitions"),
    path("requisitions/data/", views.RequisitionTable.as_view(), name="requisitions_data"),
    path("requisitions/new/", views.RequisitionAddView.as_view(), name="requisition_add"),
    path("requisitions/<int:pk>/", views.RequisitionDetailView.as_view(), name="requisition"),
    path("issues/<int:pk>/print/", views.IssuePrintView.as_view(), name="issue_print"),
    path("counts/", views.CountListView.as_view(), name="counts"),
    path("counts/<int:pk>/", views.CountDetailView.as_view(), name="count"),
    path("counts/<int:pk>/sheet/", views.CountSheetView.as_view(), name="count_sheet"),
    path("reports/use/", views.UseReportView.as_view(), name="use_report"),
    path("assets/", views.AssetListView.as_view(), name="assets"),
    path("assets/data/", views.AssetTable.as_view(), name="assets_data"),
    path("assets/new/", views.AssetAddView.as_view(), name="asset_add"),
    path("assets/register/", views.RegisterView.as_view(), name="register"),
    path("assets/<int:pk>/", views.AssetDetailView.as_view(), name="asset"),
    path("assets/<int:pk>/edit/", views.AssetEditView.as_view(), name="asset_edit"),
    path("assets/<int:pk>/tag/", views.AssetTagView.as_view(), name="asset_tag"),
    path("maintenance/", views.JobListView.as_view(), name="jobs"),
    path("contracts/", views.ContractListView.as_view(), name="contracts"),
    path("contracts/new/", views.ContractFormView.as_view(), name="contract_add"),
    path("contracts/<int:pk>/", views.ContractFormView.as_view(), name="contract"),
]
