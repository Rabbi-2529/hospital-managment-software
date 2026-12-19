"""Create a hospital that is ready to use.

A thin wrapper over `apps.tenants.services.provision_hospital`, which is the same code
the platform console and self-serve signup run.
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.subscriptions.models import Plan
from apps.tenants.services import SlugUnavailable, provision_hospital


class Command(BaseCommand):
    help = "Create a hospital with branding, standard roles and an administrator."

    def add_arguments(self, parser):
        parser.add_argument("--name", required=True, help='e.g. "Alpha General Hospital"')
        parser.add_argument("--slug", help="Subdomain and media folder. Derived from the name if omitted.")
        parser.add_argument("--admin-email", required=True)
        parser.add_argument("--admin-name", default="Hospital Administrator")
        parser.add_argument("--admin-password", help="Omitted means an unusable password; use a reset link.")
        parser.add_argument("--palette", default="clinical-teal")
        parser.add_argument("--plan", help="Plan slug. Omitted means no plan and no trial.")
        parser.add_argument("--trial-days", type=int, help="Overrides the plan's own trial length.")

    def handle(self, *args, **options):
        plan = None
        if options["plan"]:
            plan = Plan.objects.filter(slug=options["plan"]).first()
            if plan is None:
                raise CommandError(f"No plan with slug '{options['plan']}'.")

        try:
            tenant, admin = provision_hospital(
                name=options["name"],
                slug=options["slug"],
                admin_email=options["admin_email"],
                admin_name=options["admin_name"],
                admin_password=options["admin_password"],
                palette=options["palette"],
                plan=plan,
                trial_days=options["trial_days"],
            )
        except (SlugUnavailable, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(self.style.SUCCESS(f"Hospital '{tenant.name}' created (slug: {tenant.slug})"))
        self.stdout.write(f"  palette: {options['palette']}")
        self.stdout.write(f"  plan:    {plan.name if plan else 'none'}")
        if tenant.trial_ends_at:
            self.stdout.write(f"  trial:   until {timezone.localtime(tenant.trial_ends_at):%d %b %Y}")
        self.stdout.write(f"  admin:   {admin.email}")
        self.stdout.write(self.style.SUCCESS("Ready."))
