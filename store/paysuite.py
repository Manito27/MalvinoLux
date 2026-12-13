import hashlib
import hmac
from urllib.parse import urlsplit

import requests
from django.conf import settings

from .models import Payment


class PaySuiteError(Exception):
    pass


PAYSUITE_METHODS = {
    Payment.Method.MPESA: 'mpesa',
    Payment.Method.EMOLA: 'emola',
    Payment.Method.CREDIT_CARD: 'credit_card',
}


def is_paysuite_configured(currency):
    return currency == 'MZN' and bool(
        settings.PAYSUITE_API_TOKEN and settings.PAYSUITE_WEBHOOK_SECRET and settings.PAYSUITE_WEBHOOK_URL
    )


def create_payment_request(payment, order):
    if not is_paysuite_configured(payment.currency):
        raise PaySuiteError(f'O PaySuite está indisponível para pagamentos em {payment.currency}.')

    payload = {
        'amount': f'{payment.amount:.2f}',
        'reference': payment.reference,
        'description': f'Pagamento da encomenda {order.order_number}',
        'return_url': settings.PAYSUITE_RETURN_URL,
        'webhook_url': settings.PAYSUITE_WEBHOOK_URL,
    }
    method = PAYSUITE_METHODS.get(payment.method)
    if method:
        payload['method'] = method

    try:
        response = requests.post(
            f'{settings.PAYSUITE_API_URL}/payments',
            headers={
                'Authorization': f'Bearer {settings.PAYSUITE_API_TOKEN}',
                'Accept': 'application/json',
                'Content-Type': 'application/json',
            },
            json=payload,
            timeout=20,
        )
        response_data = response.json()
    except (requests.RequestException, ValueError) as error:
        raise PaySuiteError('Não foi possível contactar o PaySuite.') from error

    if not response.ok or not isinstance(response_data, dict) or response_data.get('status') != 'success':
        raise PaySuiteError(f'Não foi possível abrir o pagamento PaySuite (HTTP {response.status_code}).')

    data = response_data.get('data') or {}
    if not isinstance(data, dict) or not data.get('id') or not isinstance(data.get('checkout_url'), str):
        raise PaySuiteError('A resposta do PaySuite não contém um checkout válido.')
    try:
        url = urlsplit(data['checkout_url'])
    except ValueError as error:
        raise PaySuiteError('A resposta do PaySuite não contém um checkout válido.') from error
    if url.scheme != 'https' or not url.hostname or url.username or url.password:
        raise PaySuiteError('A resposta do PaySuite não contém um checkout válido.')
    return data


def is_valid_webhook_signature(payload, signature):
    secret = settings.PAYSUITE_WEBHOOK_SECRET
    if not secret or not signature or not signature.isascii():
        return False
    expected = hmac.new(secret.encode('utf-8'), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
