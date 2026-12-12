from collections import Counter

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import Order, Payment, Product


MANUAL_PAYMENT_METHODS = (Payment.Method.BANK_TRANSFER, Payment.Method.CASH)


def confirm_payment(payment, *, test=False):
    order = payment.order
    if not test:
        changes = []
        if order.status == Order.Status.PENDING:
            order.status = Order.Status.PROCESSING
            changes.append('status')
        if order.stock_state == Order.StockState.RESERVED:
            order.stock_state = Order.StockState.SOLD
            changes.append('stock_state')
        if changes:
            order.save(update_fields=(*changes, 'updated_at'))

    payment.status = Payment.Status.TEST_PAID if test else Payment.Status.CONFIRMED
    payment.paid_at = timezone.now()
    payment.failure_reason = ''
    payment.save(update_fields=('status', 'paid_at', 'failure_reason', 'updated_at'))


def release_stock(order):
    if order.stock_state != Order.StockState.RESERVED:
        return
    quantities = Counter()
    for product_id, quantity in order.items.exclude(product_id=None).values_list('product_id', 'quantity'):
        quantities[product_id] += quantity
    products = list(Product.objects.select_for_update().filter(pk__in=quantities).order_by('pk'))
    now = timezone.now()
    for product in products:
        product.stock += quantities[product.pk]
        product.updated_at = now
    Product.objects.bulk_update(products, ('stock', 'updated_at'))
    order.stock_state = Order.StockState.RELEASED


def cancel_unpaid_order(order):
    if order.status == Order.Status.PENDING:
        release_stock(order)
        order.status = Order.Status.CANCELLED
        order.save(update_fields=('status', 'stock_state', 'updated_at'))


def fail_payment(payment, reason):
    payment.status = Payment.Status.FAILED
    payment.failure_reason = reason
    payment.paid_at = None
    payment.save(update_fields=('status', 'failure_reason', 'paid_at', 'updated_at'))
    cancel_unpaid_order(payment.order)


@transaction.atomic
def approve_manual_payment(payment):
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    payment.refresh_from_db()
    payment.order = order
    if payment.method not in MANUAL_PAYMENT_METHODS or payment.provider != 'manual':
        raise ValidationError({'detail': 'Apenas pagamentos manuais podem ser aprovados.'})
    if payment.status == Payment.Status.CONFIRMED:
        return payment
    if payment.status != Payment.Status.PENDING or order.status != Order.Status.PENDING:
        raise ValidationError({'detail': 'A encomenda já não aceita confirmação manual.'})
    confirm_payment(payment)
    return payment
