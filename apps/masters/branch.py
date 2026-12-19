"""Which branch the person is working in.

A branch is a filter, not a security boundary -- the tenant is the boundary, and it is
enforced by the manager. So this is deliberately light: the choice lives in the
session, `request.branch` carries it for the request, and views that are branch-shaped
read it.

The one hard rule is that the branch in a session is looked up through the *scoped*
manager. A stale or tampered session value then resolves to nothing rather than to
another hospital's branch.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from .models import Branch

SESSION_KEY = "branch_id"


def resolve_branch(request):
    """The branch for this request: the one chosen, else the main one, else the first."""
    if getattr(request, "tenant", None) is None or not request.user.is_authenticated:
        return None

    chosen = request.session.get(SESSION_KEY)
    usable = Branch.objects.usable()
    if chosen:
        branch = usable.filter(pk=chosen).first()
        if branch is not None:
            return branch
        # Deleted, deactivated, or left over from another hospital's session.
        request.session.pop(SESSION_KEY, None)
    return usable.first()


class BranchMiddleware:
    """Puts `request.branch` on every request, after the tenant is known."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.branch = resolve_branch(request)
        return self.get_response(request)


def branch_context(request):
    """`branch` and `branches` for the switcher in the topbar."""
    branch = getattr(request, "branch", None)
    if branch is None:
        return {"branch": None, "branches": []}
    return {"branch": branch, "branches": list(Branch.objects.usable())}


@require_POST
def switch_branch(request, pk):
    branch = Branch.objects.usable().filter(pk=pk).first()
    if branch is None:
        messages.error(request, _("That branch is not available."))
    else:
        request.session[SESSION_KEY] = branch.pk
        messages.success(request, _("Now working in %(branch)s.") % {"branch": branch.name})
    return redirect(request.META.get("HTTP_REFERER") or "core:dashboard")
