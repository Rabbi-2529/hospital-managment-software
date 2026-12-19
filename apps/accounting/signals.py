"""Post a document to the books whenever it is saved, and take its entry away when it goes.

A payment's parts are saved after the receipt they belong to, so saving a part posts its
receipt again; the same for a sale's payments and the instalments taken off a payslip.
"""

from django.db.models.signals import post_delete, post_save

from . import posting


def _connect():
    from apps.billing.models import ReceiptPart
    from apps.hrm.models import LoanRepayment
    from apps.inventory.models import ItemMove
    from apps.pharmacy.models import SalePayment, StockMove

    from .models import MoneyEntry

    for model, kind, work, _rows in posting.documents():

        def saved(sender, instance, raw=False, work=work, **kwargs):
            if not raw:
                posting.safely(instance.tenant, work, instance)

        def gone(sender, instance, kind=kind, **kwargs):
            source = instance.kind if isinstance(instance, MoneyEntry) else kind
            posting.safely(instance.tenant, posting.unpost, source, instance.pk)

        post_save.connect(saved, sender=model, weak=False, dispatch_uid=f"books-save-{model.__name__}")
        post_delete.connect(gone, sender=model, weak=False, dispatch_uid=f"books-gone-{model.__name__}")

    def part(sender, instance, raw=False, **kwargs):
        if not raw:
            posting.safely(instance.tenant, posting.post_receipt, instance.receipt)

    def sale_part(sender, instance, raw=False, **kwargs):
        if not raw:
            posting.safely(instance.tenant, posting.post_sale, instance.sale)

    def instalment(sender, instance, raw=False, **kwargs):
        if not raw and instance.payslip_id:
            posting.safely(instance.tenant, posting.post_payslip, instance.payslip)

    def medicine_moved(sender, instance, raw=False, **kwargs):
        if not raw:
            day = posting._day(instance.moved_at)
            posting.safely(instance.tenant, posting.post_medicine_day, instance.kind, day)

    def supply_moved(sender, instance, raw=False, **kwargs):
        if not raw:
            day = posting._day(instance.moved_at)
            posting.safely(instance.tenant, posting.post_supply_day, instance.kind, day)

    post_save.connect(part, sender=ReceiptPart, weak=False, dispatch_uid="books-receipt-part")
    post_save.connect(sale_part, sender=SalePayment, weak=False, dispatch_uid="books-sale-part")
    post_save.connect(instalment, sender=LoanRepayment, weak=False, dispatch_uid="books-instalment")
    post_save.connect(medicine_moved, sender=StockMove, weak=False, dispatch_uid="books-medicine-move")
    post_save.connect(supply_moved, sender=ItemMove, weak=False, dispatch_uid="books-supply-move")


_connect()
