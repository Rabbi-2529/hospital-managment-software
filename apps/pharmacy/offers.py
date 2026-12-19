"""Which promotion a medicine is on today. The till and `selling.sell` both ask here."""

from django.utils import timezone

from .models import Promotion


def running(day=None):
    """Promotions on today, with what each covers, to ask about many medicines at once."""
    found = []
    for promotion in Promotion.objects.running(day or timezone.localdate()).prefetch_related("medicines"):
        promotion.medicine_ids = {medicine.pk for medicine in promotion.medicines.all()}
        found.append(promotion)
    return found


def covers(promotion, medicine):
    if promotion.medicine_ids:
        return medicine.pk in promotion.medicine_ids
    if promotion.category_id:
        return medicine.category_id == promotion.category_id
    return True


def best(medicine, promotions=None):
    """The biggest per-cent off `medicine` is on, or None."""
    promotions = running() if promotions is None else promotions
    on = [promotion for promotion in promotions if covers(promotion, medicine)]
    return max(on, key=lambda promotion: promotion.percent, default=None)
