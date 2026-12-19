"""Bake a hospital's palette to a static file.

The theme normally ships as an inline <style> block, which costs nothing and is always
current. Baking is for installations that would rather serve a cached stylesheet from a
CDN: run this on deploy, or after a palette change.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.template.loader import render_to_string

from apps.branding.services import resolve_branding
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Write each hospital's resolved palette to static/themes/<slug>.css"

    def add_arguments(self, parser):
        parser.add_argument("--tenant", help="Slug of a single hospital. Omit for all.")

    def handle(self, *args, **options):
        tenants = Tenant.objects.all()
        if options["tenant"]:
            tenants = tenants.filter(slug=options["tenant"])
            if not tenants.exists():
                self.stderr.write(self.style.ERROR(f"No hospital with slug '{options['tenant']}'."))
                return

        out_dir = Path(settings.BASE_DIR) / "static" / "themes"
        out_dir.mkdir(parents=True, exist_ok=True)

        for tenant in tenants:
            resolved = resolve_branding(tenant=tenant)
            css = render_to_string("branding/_theme_vars.css", {"theme": resolved.theme})
            target = out_dir / f"{tenant.slug}.css"
            target.write_text(css, encoding="utf-8")
            self.stdout.write(
                self.style.SUCCESS(f"  {tenant.slug} -> {target.relative_to(settings.BASE_DIR)}")
            )
        self.stdout.write(self.style.SUCCESS("Done."))
