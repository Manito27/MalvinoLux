import hashlib
import hmac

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


def create_payment_request(payment, order):
    if not settings.PAYSUITE_API_TOKEN:
        raise PaySuiteError('O PaySuite ainda não está configurado no servidor.')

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

    if not response.ok or response_data.get('status') != 'success':
        message = response_data.get('message') or f'PaySuite respondeu com o estado {response.status_code}.'
        raise PaySuiteError(message)

    data = response_data.get('data') or {}
    if not data.get('id') or not data.get('checkout_url'):
        raise PaySuiteError('A resposta do PaySuite não contém um checkout válido.')
    return data


def is_valid_webhook_signature(payload, signature):
    secret = settings.PAYSUITE_WEBHOOK_SECRET
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode('utf-8'), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
