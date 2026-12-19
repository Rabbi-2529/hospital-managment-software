from apps.core.events import listen
from apps.core.tenancy import tenant_context

from . import hooks
from .events import HEARD


@listen
def tell_webhooks(event, thing, **_about):
    name = HEARD.get(event)
    if name is not None:
        with tenant_context(thing.tenant):
            hooks.write_down(name, thing)
