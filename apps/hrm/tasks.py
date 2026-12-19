from celery import shared_task

from apps.core.jobs import each_hospital

from . import people


@shared_task
def close_staff_accounts():
    """Switch off the sign-in of everybody whose last day has passed."""
    return each_hospital(people.close_accounts)
