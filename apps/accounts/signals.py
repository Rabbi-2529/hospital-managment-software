"""Record who signed in, and who tried.

Stored whether or not the attempt matched a user, which is why `LoginActivity` is not
tenant-owned (see its docstring).
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver

from .models import LoginActivity


def _client_ip(request):
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _user_agent(request):
    return (request.META.get("HTTP_USER_AGENT", "") if request else "")[:300]


@receiver(user_logged_in)
def record_successful_login(sender, request, user, **kwargs):
    LoginActivity.objects.create(
        tenant=user.tenant,
        user=user,
        email_attempted=user.email,
        result=LoginActivity.Result.SUCCESS,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )


def record_blocked_login(request, email):
    """A try refused before the password was even looked at: too many wrong ones."""
    user = get_user_model().objects.filter(email__iexact=email).first()
    LoginActivity.objects.create(
        tenant=user.tenant if user else None,
        user=user,
        email_attempted=email[:254],
        result=LoginActivity.Result.LOCKED,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )


@receiver(user_login_failed)
def record_failed_login(sender, credentials, request=None, **kwargs):
    email = (credentials or {}).get("username") or (credentials or {}).get("email") or ""
    user = get_user_model().objects.filter(email__iexact=email).first()
    LoginActivity.objects.create(
        tenant=user.tenant if user else None,
        user=user,
        email_attempted=email[:254],
        result=LoginActivity.Result.FAILED,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )
