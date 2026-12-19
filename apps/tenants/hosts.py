"""Which hostnames this installation answers to: its own, every hospital's subdomain, and the
custom domains hospitals have verified.

Django's `ALLOWED_HOSTS` is a fixed list, and custom domains are added while the site runs. With
`CUSTOM_DOMAINS_ENABLED`, production sets `ALLOWED_HOSTS = ["*"]` and this middleware does the
checking instead: `HOST_PATTERNS` (the fixed list) first, then the verified domains.

`domain_check` is what Caddy's on-demand TLS asks before it fetches a certificate for a name it
has not seen: yes only for names that are ours. Without it anybody pointing a domain here could
make the server request certificates for it.
"""

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseBadRequest
from django.http.request import split_domain_port, validate_host
from django.views.decorators.http import require_GET

from .models import Tenant, TenantDomain

KEPT = 300


def _verified(host):
    key = f"host-ok:{host}"
    found = cache.get(key)
    if found is None:
        found = TenantDomain.objects.filter(hostname=host, is_verified=True).exists()
        cache.set(key, found, KEPT)
    return found


def _subdomain_of_a_hospital(host):
    base = settings.BASE_DOMAIN.lower()
    if not host.endswith(f".{base}"):
        return False
    label = host[: -len(base) - 1]
    return "." not in label and Tenant.objects.filter(slug=label, is_active=True).exists()


def answers_to(host):
    host = host.lower().rstrip(".")
    patterns = getattr(settings, "HOST_PATTERNS", settings.ALLOWED_HOSTS)
    return validate_host(host, patterns) or _verified(host)


class HostCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "CUSTOM_DOMAINS_ENABLED", False):
            host, _port = split_domain_port(request._get_raw_host())
            if not host or not answers_to(host):
                return HttpResponseBadRequest("Unknown host.")
        return self.get_response(request)


@require_GET
def domain_check(request):
    host = (request.GET.get("domain") or "").lower().rstrip(".")
    ours = host and (
        host == settings.BASE_DOMAIN.lower() or _subdomain_of_a_hospital(host) or _verified(host)
    )
    return HttpResponse("ok" if ours else "no", status=200 if ours else 404, content_type="text/plain")
