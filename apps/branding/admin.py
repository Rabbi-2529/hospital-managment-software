from django.contrib import admin

from .models import SiteIdentity, ThemePreset, ThemeSetting

admin.site.register([SiteIdentity, ThemePreset, ThemeSetting])
