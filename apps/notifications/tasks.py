from django.core.management import call_command

from celery import shared_task

from apps.core.jobs import each_hospital

from . import daily


@shared_task
def send_messages():
    call_command("send_messages")


@shared_task
def send_daily_messages():
    return each_hospital(daily.run)
