"""The console's table base.

Everything here runs inside `bypass_tenant()`: the console's whole job is to look across
hospitals, and this is the one app allowed to do that.
"""

from apps.core.datatables import BaseDataTableView
from apps.core.tenancy import bypass_tenant

from .mixins import PlatformPermissionMixin


class PlatformDataTableView(PlatformPermissionMixin, BaseDataTableView):
    """A server-side table over every hospital's rows at once.

    The bypass wraps the whole response, not just the queryset: counting, paging and the
    CSV export all re-evaluate the queryset, and a bypass that ended early would make
    those return nothing.
    """

    def get(self, request, *args, **kwargs):
        with bypass_tenant():
            return super().get(request, *args, **kwargs)
