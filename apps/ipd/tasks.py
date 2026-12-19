from celery import shared_task

from apps.core.jobs import each_hospital

from . import billing, services


def _night(tenant):
    stays, lines = billing.post_for_tenant(tenant)
    return {"stays": stays, "charges": lines, "beds_released": services.release_lapsed_reservations(tenant)}


@shared_task
def post_ipd_charges():
    """Last night's bed, nursing and visit charges, and beds nobody came for. Safe to run twice."""
    return each_hospital(_night)
