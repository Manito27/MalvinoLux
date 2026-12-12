import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .fulfillment import confirm_payment, fail_payment
from .models import Cart, Customer, Order, Payment


logger = logging.getLogger(__name__)
PROVIDER = 'stripe'
METHODS = (Payment.Method.VISA, Payment.Method.STRIPE)
FX_QUOTES_API_VERSION = '2026-09-30.preview'
ZERO_DECIMAL_CURRENCIES = frozenset((
    'bif', 'clp', 'djf', 'gnf', 'jpy', 'kmf', 'krw', 'mga', 'pyg', 'rwf', 'ugx', 'vnd', 'vuv',
    'xaf', 'xof', 'xpf',
))
THREE_DECIMAL_CURRENCIES = frozenset(('bhd', 'jod', 'kwd', 'omr', 'tnd'))
SESSION_EVENTS = (
    'checkout.session.completed',
    'checkout.session.async_payment_succeeded',
    'checkout.session.async_payment_failed',
    'checkout.session.expired',
)


class StripeCheckoutError(Exception):
    pass


def pending_payment(cart):
    return cart.checkout_payments.filter(
        provider=PROVIDER, status=Payment.Status.PENDING,
    ).select_related('order').first()


def validated_return_url():
    url = urlsplit(settings.STRIPE_RETURN_URL)
    if not url.hostname or url.username or url.password or (
        url.scheme != 'https' and not (settings.DEBUG and url.scheme == 'http')
    ):
        raise ValueError('STRIPE_RETURN_URL inválida.')
    return url


def return_urls(order_id):
    url = validated_return_url()
    query = dict(parse_qsl(url.query, keep_blank_values=True), order_id=order_id)
    return {
        f'{result}_url': urlunsplit(url._replace(query=urlencode(dict(query, stripe_checkout=result))))
        for result in ('success', 'cancel')
    }


def is_configured():
    if not (is_test_mode() or is_live_mode()):
        return False
    try:
        url = validated_return_url()
    except ValueError:
        return False
    return settings.STRIPE_WEBHOOK_SECRET.startswith('whsec_') or (
        settings.DEBUG and is_test_mode() and url.hostname in ('localhost', '127.0.0.1', '::1')
    )


def is_test_mode():
    return settings.STRIPE_SECRET_KEY.startswith(('sk_test_', 'rk_test_'))


def is_live_mode():
    return settings.STRIPE_SECRET_KEY.startswith(('sk_live_', 'rk_live_'))


def localization_enabled():
    currency = settings.STRIPE_SETTLEMENT_CURRENCY
    return len(currency) == 3 and currency.isascii() and currency.isalpha()


def stripe_client():
    return stripe.StripeClient(
        settings.STRIPE_SECRET_KEY,
        http_client=stripe.RequestsClient(timeout=10),
        max_network_retries=1,
    )


def sessions_api():
    return stripe_client().v1.checkout.sessions


def checkout_exchange_rate(source_currency, settlement_currency):
    if source_currency == settlement_currency:
        return Decimal('1')
    try:
        quote = stripe_client().raw_request(
            'post', '/v1/fx_quotes', stripe_version=FX_QUOTES_API_VERSION,
            from_currencies=[source_currency], to_currency=settlement_currency, lock_duration='none',
        ).data
        rate = Decimal(str(quote['rates'][source_currency]['rate_details']['base_rate']))
        if quote['to_currency'] != settlement_currency or not rate.is_finite() or rate <= 0:
            raise ValueError('Cotação Stripe inválida.')
    except stripe.StripeError as error:
        logger.warning('Falha ao consultar cotação Stripe. Código: %s', error.code)
        raise StripeCheckoutError('A conversão de moeda está indisponível. Tenta novamente ou paga em MZN.') from error
    except (InvalidOperation, KeyError, TypeError, ValueError) as error:
        logger.warning('A Stripe devolveu uma cotação inválida para %s/%s.', source_currency, settlement_currency)
        raise StripeCheckoutError('A conversão de moeda está indisponível. Tenta novamente ou paga em MZN.') from error
    return rate


def checkout_unit_amount(price, rate, currency):
    converted_price = price * rate
    if currency in ('isk', 'ugx'):
        return int(converted_price.to_integral_value(rounding=ROUND_HALF_UP)) * 100
    if currency in ZERO_DECIMAL_CURRENCIES:
        return int(converted_price.to_integral_value(rounding=ROUND_HALF_UP))
    amount = int((converted_price * 100).to_integral_value(rounding=ROUND_HALF_UP))
    # Stripe requires a trailing zero for charges in three-decimal currencies.
    return amount * 10 if currency in THREE_DECIMAL_CURRENCIES else amount


def create_checkout_session(payment, order, items):
    localized = payment.method == Payment.Method.STRIPE
    source_currency = payment.currency.lower()
    currency = settings.STRIPE_SETTLEMENT_CURRENCY if localized else source_currency
    rate = checkout_exchange_rate(source_currency, currency)
    params = {
        **return_urls(order.pk),
        'mode': 'payment',
        'locale': 'auto' if localized else 'pt',
        'adaptive_pricing': {'enabled': localized},
        'client_reference_id': payment.reference,
        'metadata': {'order_number': order.order_number, 'payment_reference': payment.reference},
        'expires_at': int((timezone.now() + timedelta(minutes=45)).timestamp()),
        'customer_email': order.customer.email,
        'line_items': [{
            'quantity': item.quantity,
            'price_data': {
                'currency': currency,
                'unit_amount': checkout_unit_amount(item.unit_price, rate, currency),
                'product_data': {'name': item.product_name},
            },
        } for item in items],
    }
    if not localized:
        params['payment_method_types'] = ['card']
    payment.checkout_currency = currency
    payment.checkout_amount_minor = sum(
        item['quantity'] * item['price_data']['unit_amount'] for item in params['line_items']
    )
    if payment.checkout_amount_minor <= 0:
        raise StripeCheckoutError('O total da encomenda está abaixo do mínimo na moeda do checkout.')
    try:
        session = sessions_api().create(params, options={'idempotency_key': payment.reference})
    except stripe.StripeError as error:
        logger.warning('Falha ao criar checkout Stripe. Código: %s', error.code)
        if error.code in ('amount_too_small', 'amount_too_large'):
            raise StripeCheckoutError('O total da encomenda está fora dos limites de pagamento da Stripe.') from error
        raise StripeCheckoutError('Não foi possível abrir o pagamento na Stripe. Tenta novamente.') from error
    if not (
        session.get('id') and session.get('url') and session.get('status') == 'open'
        and session.get('livemode') is (not is_test_mode())
        and session_matches_payment(session, payment)
    ):
        raise StripeCheckoutError('A Stripe devolveu uma sessão de pagamento inválida.')
    return session


def get_checkout_session(payment, *, cancel=False):
    sessions = sessions_api()
    try:
        session = sessions.retrieve(payment.provider_payment_id)
        if cancel and session.get('status') == 'open':
            try:
                return sessions.expire(payment.provider_payment_id)
            except stripe.InvalidRequestError:
                # The buyer may have completed the session in another tab.
                session = sessions.retrieve(payment.provider_payment_id)
                if session.get('status') == 'open':
                    raise
        return session
    except stripe.StripeError as error:
        logger.warning('Falha ao consultar checkout Stripe. Código: %s', error.code)
        raise StripeCheckoutError('Não foi possível verificar o estado do pagamento na Stripe. Tenta novamente.') from error


def reconcile_payment(payment, *, cancel=False):
    if payment.status != Payment.Status.PENDING:
        return payment, ''

    if is_live_mode() and is_untracked_test_checkout(payment):
        return close_test_checkout(payment), ''

    session = get_checkout_session(payment, cancel=cancel)
    payment = apply_checkout_session(payment, session)
    if payment.status == Payment.Status.PENDING and session.get('status') == 'open':
        return payment, session.get('url') or ''
    return payment, ''


def is_untracked_test_checkout(payment):
    return (
        payment.provider_payment_id.startswith('cs_test_')
        and payment.order.stock_state == Order.StockState.UNTRACKED
    )


def lock_checkout_payment(payment):
    # Use the same customer lock for checkout, cart edits and webhook delivery.
    Customer.objects.select_for_update().get(pk=payment.order.customer_id)
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    payment.refresh_from_db()
    payment.order = order


@transaction.atomic
def close_test_checkout(payment):
    lock_checkout_payment(payment)
    if payment.status == Payment.Status.PENDING and is_untracked_test_checkout(payment):
        fail_payment(payment, 'A sessão de teste foi encerrada após a mudança para pagamentos reais.')
    return payment


def session_matches_payment(session, payment):
    expected_amount = payment.checkout_amount_minor
    if expected_amount is None:
        expected_amount = int(payment.amount * 100)
    expected_currency = payment.checkout_currency or payment.currency.lower()
    return (
        session.get('mode') == 'payment'
        and session.get('client_reference_id') == payment.reference
        and session.get('amount_total') == expected_amount
        and session.get('currency') == expected_currency
    )


@transaction.atomic
def apply_checkout_session(payment, session, event_type=None):
    if (
        session.get('id') != payment.provider_payment_id
        or type(session.get('livemode')) is not bool
        or not session_matches_payment(session, payment)
    ):
        logger.warning('Sessão Stripe divergente para o pagamento %s.', payment.pk)
        raise StripeCheckoutError('Os dados da sessão Stripe não correspondem ao pagamento.')

    lock_checkout_payment(payment)
    if payment.status != Payment.Status.PENDING:
        return payment

    session_status = session.get('status')
    paid = session_status == 'complete' and session.get('payment_status') == 'paid'
    expired = session_status == 'expired'
    failed = session_status == 'complete' and event_type == 'checkout.session.async_payment_failed'
    if not (paid or expired or failed):
        return payment

    if paid:
        confirm_payment(payment, test=not session['livemode'])
        Cart.objects.filter(pk=payment.checkout_cart_id, status=Cart.Status.ACTIVE).update(
            status=Cart.Status.CONVERTED, updated_at=payment.paid_at,
        )
    else:
        fail_payment(
            payment,
            'A sessão de pagamento Stripe expirou ou foi cancelada.' if expired else 'A Stripe não confirmou o pagamento.',
        )
    return payment
