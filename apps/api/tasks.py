from celery import shared_task

from apps.core.jobs import each_hospital

from . import hooks, keys


@shared_task
def send_webhooks():
    each_hospital(keys.tidy)
    return each_hospital(hooks.send_waiting)
