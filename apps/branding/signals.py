from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import SiteIdentity, ThemePreset, ThemeSetting
from .services import invalidate


@receiver([post_save, post_delete], sender=SiteIdentity)
@receiver([post_save, post_delete], sender=ThemeSetting)
@receiver([post_save, post_delete], sender=ThemePreset)
def clear_branding_cache(sender, instance, **kwargs):
    """A hospital's new colours must show on the very next request, not in six hours."""
    if instance.tenant_id:
        invalidate(instance.tenant_id)
