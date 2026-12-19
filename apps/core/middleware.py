from django.utils import translation

from .tenancy import reset_current_tenant, set_current_tenant


class TenantMiddleware:
    """Activates the logged-in user's tenant for the rest of the request.

    Platform staff (`is_platform_staff`) have no tenant, so tenant-scoped querysets
    return nothing for them until `apps.platform` deliberately bypasses scoping.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        tenant = user.tenant if user is not None and user.is_authenticated else None
        request.tenant = tenant
        token = set_current_tenant(tenant)
        try:
            return self.get_response(request)
        finally:
            reset_current_tenant(token)


class UserLanguageMiddleware:
    """Which language a page is in: the person's own choice, else their hospital's.

    Signed in, it is what they picked, else the hospital's default (Appearance >
    Identity). Signed out, a choice made on the login page (Django's language cookie)
    wins, else the hospital's default when the address names one, else Django's own
    guess from the browser. Must run after TenantMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        language = self.choose(request)
        if language:
            translation.activate(language)
            request.LANGUAGE_CODE = translation.get_language()
        try:
            response = self.get_response(request)
        finally:
            # The language is kept per thread. Left on, the next thing this thread does
            # outside a request (a job, a message sent) would be in this person's language.
            translation.deactivate()
        if language:
            response.headers.setdefault("Content-Language", language)
        return response

    @staticmethod
    def choose(request):
        from django.conf import settings

        known = {code for code, _name in settings.LANGUAGES}
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and getattr(user, "language", "") in known:
            return user.language
        anonymous = user is None or not user.is_authenticated
        if anonymous and request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME) in known:
            return None  # LocaleMiddleware has already honoured it
        tenant = getattr(request, "tenant", None)
        if tenant is not None:
            from apps.branding.services import get_site_identity

            identity = get_site_identity(tenant, create=False)
            if identity is not None and identity.default_language in known:
                return identity.default_language
        return None
