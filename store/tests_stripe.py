import hashlib
import hmac
import json
import time
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import stripe
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase

from .models import Cart, CartItem, Category, Customer, Order, Payment, Product


WEBHOOK_SECRET = 'whsec_local_fixture'


@override_settings(
    DEBUG=False,
    SECURE_SSL_REDIRECT=False,
    STRIPE_SECRET_KEY='sk_live_local_fixture',
    STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET,
    STRIPE_RETURN_URL='https://shop.example/?language=pt',
    PAYSUITE_API_TOKEN='',
    PAYMENTS_TEST_MODE=False,
)
class StripeCheckoutTests(APITestCase):
    orders_url = '/api/v1/orders/'
    cart_url = '/api/v1/cart/'
    webhook_url = '/api/v1/payments/stripe/webhook/'

    def setUp(self):
        user = get_user_model().objects.create_user(username='buyer', email='buyer@example.com')
        self.customer = Customer.objects.create(user=user, name='Cliente', contact='841234567')
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {Token.objects.create(user=user).key}')
        self.cart = Cart.objects.create(customer=self.customer)
        product = Product.objects.create(
            name='Casaco', category=Category.objects.create(name='Coleção'),
            price=Decimal('123.45'), stock=8,
        )
        self.item = CartItem.objects.create(cart=self.cart, product=product, quantity=2)
        mock_api = patch('store.stripe_checkout.sessions_api')
        self.sessions = mock_api.start().return_value
        self.addCleanup(mock_api.stop)
        self.sessions.create.side_effect = self.open_session

    def open_session(self, params, *, options):
        return {
            'id': 'cs_live_checkout',
            'url': 'https://checkout.stripe.com/c/pay/cs_live_checkout',
            'status': 'open',
            'payment_status': 'unpaid',
            'livemode': settings.STRIPE_SECRET_KEY.startswith('sk_live_'),
            'mode': 'payment',
            'client_reference_id': params['client_reference_id'],
            'amount_total': 24690,
            'currency': 'mzn',
        }

    def checkout(self):
        result = self.client.post(self.orders_url, {'method': 'visa'}, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return Payment.objects.get(provider='stripe')

    def session(self, payment, **updates):
        return {
            'id': payment.provider_payment_id,
            'mode': 'payment',
            'client_reference_id': payment.reference,
            'amount_total': 24690,
            'currency': 'mzn',
            'status': 'complete',
            'payment_status': 'paid',
            'livemode': True,
            **updates,
        }

    def webhook(self, event_type, session, *, secret=WEBHOOK_SECRET):
        payload = json.dumps({
            'id': 'evt_fixture', 'object': 'event', 'type': event_type, 'data': {'object': session},
        }).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(secret.encode(), timestamp.encode() + b'.' + payload, hashlib.sha256).hexdigest()
        return APIClient().post(
            self.webhook_url, payload, content_type='application/json',
            HTTP_STRIPE_SIGNATURE=f't={timestamp},v1={signature}',
        )

    def test_checkout_uses_server_price_and_resumes_the_same_session(self):
        options = self.client.get('/api/v1/payments/options/').data
        self.assertIn('visa', options['methods'])
        self.assertFalse(options['paysuite_enabled'])
        payment = self.checkout()
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 6)
        self.assertEqual(payment.order.stock_state, Order.StockState.RESERVED)
        params = self.sessions.create.call_args.args[0]
        self.assertEqual(params['line_items'], [{
            'quantity': 2,
            'price_data': {'currency': 'mzn', 'unit_amount': 12345, 'product_data': {'name': 'Casaco'}},
        }])
        self.assertEqual(params['payment_method_types'], ['card'])
        self.assertEqual(self.sessions.create.call_args.kwargs['options']['idempotency_key'], payment.reference)
        for result in ('success', 'cancel'):
            self.assertEqual(parse_qs(urlsplit(params[f'{result}_url']).query), {
                'language': ['pt'], 'order_id': [str(payment.order_id)], 'stripe_checkout': [result],
            })

        repeat = self.client.post(self.orders_url, {'method': 'visa'}, format='json')
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.data['checkout_url'], payment.checkout_url)
        self.sessions.create.assert_called_once()
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 6)
        self.assertEqual(self.client.get(self.cart_url).data['stripe_checkout']['order_id'], payment.order_id)
        self.assertEqual(self.client.patch(
            f'{self.cart_url}items/{self.item.pk}/', {'quantity': 1}, format='json',
        ).status_code, 400)
        self.assertEqual(self.client.post(self.orders_url, {'method': 'cash'}, format='json').status_code, 409)

    @override_settings(STRIPE_SECRET_KEY='', PAYMENTS_TEST_MODE=True)
    def test_visa_unavailable_without_credentials_even_in_simulation_mode(self):
        self.assertNotIn('visa', self.client.get('/api/v1/payments/options/').data['methods'])
        response = self.client.post(self.orders_url, {'method': 'visa'}, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Order.objects.exists())

    def test_provider_failure_rolls_back_checkout_and_preserves_cart(self):
        self.sessions.create.side_effect = stripe.APIConnectionError('offline')
        self.assertEqual(self.client.post(self.orders_url, {'method': 'visa'}, format='json').status_code, 503)
        self.assertFalse(Order.objects.exists())
        self.assertIsNone(self.client.get(self.cart_url).data['stripe_checkout'])
        self.assertEqual(self.client.get(self.cart_url).data['item_count'], 2)
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 8)

    def test_webhook_checks_signature_amount_and_payment_status(self):
        payment = self.checkout()
        event = 'checkout.session.completed'
        self.assertEqual(self.webhook(event, self.session(payment), secret='wrong').status_code, 400)
        self.assertEqual(self.webhook(event, self.session(payment, amount_total=1)).status_code, 400)
        self.assertEqual(self.webhook(event, self.session(payment, currency='usd')).status_code, 400)
        self.assertEqual(self.webhook(event, self.session(payment, payment_status='unpaid')).status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(self.client.get(f'{self.orders_url}{payment.order_id}/invoice/').status_code, 409)

    def test_signed_webhook_confirms_once_and_unlocks_invoice(self):
        payment = self.checkout()
        event = 'checkout.session.completed'
        self.assertEqual(self.webhook(event, self.session(payment)).status_code, 200)
        payment.refresh_from_db()
        first_paid_at = payment.paid_at
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)
        self.assertEqual(payment.order.status, Order.Status.PROCESSING)
        self.assertEqual(payment.order.stock_state, Order.StockState.SOLD)
        self.assertEqual(self.webhook(event, self.session(payment)).status_code, 200)
        self.assertEqual(self.webhook(
            'checkout.session.expired', self.session(payment, status='expired', payment_status='unpaid'),
        ).status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)
        self.assertEqual(payment.paid_at, first_paid_at)
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 6)
        response = self.client.get(f'{self.orders_url}{payment.order_id}/invoice/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertEqual(self.client.get(self.cart_url).data['item_count'], 0)

    def test_cancel_expires_remote_session_and_keeps_cart_items(self):
        payment = self.checkout()
        self.sessions.retrieve.return_value = self.session(payment, status='open', payment_status='unpaid')
        self.sessions.expire.return_value = self.session(payment, status='expired', payment_status='unpaid')
        response = self.client.post(f'{self.orders_url}{payment.order_id}/stripe/', {'action': 'cancel'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], Payment.Status.FAILED)
        self.sessions.expire.assert_called_once_with(payment.provider_payment_id)
        payment.order.refresh_from_db()
        self.assertEqual(payment.order.status, Order.Status.CANCELLED)
        self.assertEqual(payment.order.stock_state, Order.StockState.RELEASED)
        self.assertEqual(self.webhook(
            'checkout.session.expired', self.session(payment, status='expired', payment_status='unpaid'),
        ).status_code, 200)
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 8)
        cart = self.client.get(self.cart_url).data
        self.assertIsNone(cart['stripe_checkout'])
        self.assertEqual(cart['item_count'], 2)

    def test_expired_webhook_releases_cart_for_manual_checkout(self):
        payment = self.checkout()
        self.assertEqual(self.webhook(
            'checkout.session.expired', self.session(payment, status='expired', payment_status='unpaid'),
        ).status_code, 200)
        response = self.client.post(self.orders_url, {'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['requires_admin_approval'])
        self.assertEqual(response.data['payments'][0]['provider'], 'manual')
        self.assertEqual(self.client.get(self.cart_url).data['item_count'], 0)

    @override_settings(PAYSUITE_API_TOKEN='paysuite_fixture')
    def test_paysuite_checkout_still_converts_cart(self):
        with patch('store.views.create_payment_request', return_value={
            'id': 'paysuite_fixture', 'checkout_url': 'https://provider.example/checkout',
        }) as request_payment:
            response = self.client.post(self.orders_url, {'method': 'mpesa'}, format='json')
        self.assertEqual(response.status_code, 201)
        request_payment.assert_called_once()
        self.assertEqual(response.data['checkout_url'], 'https://provider.example/checkout')
        self.assertEqual(self.client.get(self.cart_url).data['item_count'], 0)
        self.sessions.create.assert_not_called()

    def test_orders_cannot_be_reconciled_by_another_customer(self):
        payment = self.checkout()
        user = get_user_model().objects.create_user(username='other')
        Customer.objects.create(user=user, name='Outra pessoa', contact='')
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {Token.objects.create(user=user).key}')
        response = self.client.post(f'{self.orders_url}{payment.order_id}/stripe/', {'action': 'cancel'}, format='json')
        self.assertEqual(response.status_code, 404)
        self.sessions.retrieve.assert_not_called()

    @override_settings(
        DEBUG=True, STRIPE_SECRET_KEY='sk_test_local_fixture',
        STRIPE_WEBHOOK_SECRET='', STRIPE_RETURN_URL='http://localhost:5173/',
    )
    def test_local_sandbox_reconciles_payment_on_return_without_webhook(self):
        options = self.client.get('/api/v1/payments/options/').data
        self.assertIn('visa', options['methods'])
        self.assertTrue(options['stripe_test_mode'])
        payment = self.checkout()
        self.sessions.retrieve.return_value = self.session(payment, livemode=False)
        response = self.client.post(f'{self.orders_url}{payment.order_id}/stripe/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], Payment.Status.TEST_PAID)
        payment.order.refresh_from_db()
        self.assertEqual(payment.order.status, Order.Status.PENDING)
        self.assertEqual(payment.order.stock_state, Order.StockState.UNTRACKED)
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 8)

    @override_settings(STRIPE_WEBHOOK_SECRET='')
    def test_webhook_is_required_outside_local_sandbox(self):
        for debug, key, url in (
            (False, 'sk_test_fixture', 'https://localhost:5173/'),
            (True, 'sk_test_fixture', 'https://shop.example/'),
            (True, 'sk_live_fixture', 'http://localhost:5173/'),
        ):
            with self.subTest(debug=debug, key=key, url=url), self.settings(
                DEBUG=debug, STRIPE_SECRET_KEY=key, STRIPE_RETURN_URL=url,
            ):
                self.assertNotIn('visa', self.client.get('/api/v1/payments/options/').data['methods'])
                self.assertEqual(self.client.post(self.orders_url, {'method': 'visa'}, format='json').status_code, 503)
        self.sessions.create.assert_not_called()
