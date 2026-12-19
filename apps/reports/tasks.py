from celery import shared_task

from apps.core.jobs import each_hospital

from .sending import send_due


@shared_task
def send_reports():
    return each_hospital(send_due)
