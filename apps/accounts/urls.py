from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.LoginView.as_view(), name="login"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("password/change/", views.PasswordChangeView.as_view(), name="password_change"),
    path("password/reset/", views.PasswordResetView.as_view(), name="password_reset"),
    path("password/reset/sent/", views.PasswordResetDoneView.as_view(), name="password_reset_done"),
    path(
        "password/reset/<uidb64>/<token>/",
        views.PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path("password/reset/done/", views.PasswordResetCompleteView.as_view(), name="password_reset_complete"),
    path("staff/", views.UserListView.as_view(), name="user_list"),
    path("staff/data/", views.UserTableView.as_view(), name="user_table"),
    path("staff/add/", views.UserCreateView.as_view(), name="user_add"),
    path("staff/<int:pk>/edit/", views.UserUpdateView.as_view(), name="user_edit"),
    path("roles/", views.RoleListView.as_view(), name="role_list"),
    path("roles/data/", views.RoleTableView.as_view(), name="role_table"),
    path("roles/add/", views.RoleCreateView.as_view(), name="role_add"),
    path("roles/<int:pk>/edit/", views.RoleUpdateView.as_view(), name="role_edit"),
    path("roles/<int:pk>/delete/", views.RoleDeleteView.as_view(), name="role_delete"),
    path("roles/matrix/", views.PermissionMatrixView.as_view(), name="permission_matrix"),
    path("activity/", views.LoginActivityListView.as_view(), name="login_activity"),
    path("activity/data/", views.LoginActivityTableView.as_view(), name="login_activity_table"),
    path("profile/", views.ProfileView.as_view(), name="profile"),
    path("profile/theme/", views.ThemePreferenceView.as_view(), name="theme_preference"),
    path("profile/theme/toggle/", views.toggle_theme_mode, name="toggle_theme_mode"),
    path("language/", views.choose_language, name="language"),
]
