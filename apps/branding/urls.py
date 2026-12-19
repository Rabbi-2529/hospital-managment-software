from django.urls import path

from . import views

app_name = "branding"

urlpatterns = [
    path("branding/", views.IdentityView.as_view(), name="identity"),
    path("appearance/", views.AppearanceView.as_view(), name="appearance"),
    path("palettes/", views.PresetListView.as_view(), name="preset_list"),
    path("palettes/import/", views.PresetImportView.as_view(), name="preset_import"),
    path("palettes/activate/", views.activate_preset, name="preset_activate"),
    path("palettes/clone/<str:key>/", views.clone_preset, name="preset_clone"),
    path("palettes/<int:pk>/edit/", views.PresetUpdateView.as_view(), name="preset_edit"),
    path("palettes/<int:pk>/delete/", views.PresetDeleteView.as_view(), name="preset_delete"),
    path("palettes/<int:pk>/export/", views.export_preset, name="preset_export"),
    path("theme/tokens/", views.preview_tokens, name="theme_tokens"),
]
