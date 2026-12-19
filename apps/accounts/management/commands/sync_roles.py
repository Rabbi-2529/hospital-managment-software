"""Bring every hospital's Hospital Admin role up to date with the current build.

Run this after deploying a release that adds models. Roles are created when a
hospital is provisioned, so a hospital that existed before a phase shipped has an
admin role that cannot reach anything that phase added -- which is exactly how a
hospital administrator got a 403 on the patient list the day Phase 7 landed.

Only the "everything" role is refreshed. A role a hospital has tuned for itself is
theirs, and silently rewriting it would be worse than leaving it behind. But left
behind it is: a doctor in an older hospital cannot open a consultation until somebody
says so, either role by role on the roles page or here with --standard-roles.
"""

from django.core.management.base import BaseCommand

from apps.accounts.services import ensure_default_roles, grant_new_module_access, sync_role_permissions
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Refresh the Hospital Admin role of every hospital (or one, with --slug)."

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="Only this hospital.")
        parser.add_argument(
            "--create-missing",
            action="store_true",
            help="Also create any standard role the hospital does not have yet.",
        )

        parser.add_argument(
            "--standard-roles",
            action="store_true",
            help="Also give Doctor, Nurse and the other standard roles access to modules "
            "added since. Adds only, and never widens access a role already has.",
        )

    def handle(self, *args, **options):
        # No tenancy bypass needed: Tenant is the hospital table itself, not something
        # owned by a hospital, so its manager is not scoped.
        tenants = Tenant.objects.all()
        if options.get("slug"):
            tenants = tenants.filter(slug=options["slug"])
        tenants = list(tenants)

        touched = 0
        for tenant in tenants:
            if options["create_missing"]:
                made = ensure_default_roles(tenant)
                for role in made:
                    self.stdout.write(f"  {tenant.slug}: created role {role.name}")
            changes = sync_role_permissions(tenant)
            if options["standard_roles"]:
                changes += grant_new_module_access(tenant)
            for name, added in changes:
                touched += 1
                self.stdout.write(f"  {tenant.slug}: {name} gained {added} permission(s)")

        self.stdout.write(
            self.style.SUCCESS(
                f"Checked {len(tenants)} hospital(s); {touched} role(s) updated."
                if touched
                else f"Checked {len(tenants)} hospital(s); everything already up to date."
            )
        )
