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

from . import stripe_checkout
from .models import Cart, CartItem, Category, Customer, Order, Payment, Product


WEBHOOK_SECRET = 'whsec_local_fixture'


@override_settings(
    DEBUG=False,
    SECURE_SSL_REDIRECT=False,
    STRIPE_SECRET_KEY='sk_live_local_fixture',
    STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET,
    STRIPE_RETURN_URL='https://shop.example/?language=pt',
    STRIPE_SETTLEMENT_CURRENCY='',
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
        line_items = params['line_items']
        live = settings.STRIPE_SECRET_KEY.startswith('sk_live_')
        mode = 'live' if live else 'test'
        session_id = f'cs_{mode}_fixture_{self.sessions.create.call_count}'
        return {
            'id': session_id,
            'url': f'https://checkout.stripe.com/c/pay/{session_id}',
            'status': 'open',
            'payment_status': 'unpaid',
            'livemode': live,
            'mode': 'payment',
            'client_reference_id': params['client_reference_id'],
            'amount_total': sum(item['quantity'] * item['price_data']['unit_amount'] for item in line_items),
            'currency': line_items[0]['price_data']['currency'],
        }

    def checkout(self, method='visa'):
        result = self.client.post(self.orders_url, {'method': method}, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        return Payment.objects.get(provider='stripe')

    def session(self, payment, **updates):
        return {
            'id': payment.provider_payment_id,
            'mode': 'payment',
            'client_reference_id': payment.reference,
            'amount_total': payment.checkout_amount_minor or int(payment.amount * 100),
            'currency': payment.checkout_currency or payment.currency.lower(),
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
        self.assertNotIn('stripe', options['methods'])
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
        self.assertEqual(params['adaptive_pricing'], {'enabled': False})
        self.assertEqual(self.sessions.create.call_args.kwargs['options']['idempotency_key'], payment.reference)
        for result in ('success', 'cancel'):
            self.assertEqual(parse_qs(urlsplit(params[f'{result}_url']).query), {
                'language': ['pt'], 'order_id': [str(payment.order_id)], 'stripe_checkout': [result],
            })

        current_url = 'https://checkout.stripe.com/c/pay/cs_fixture_1#current'
        self.sessions.retrieve.return_value = self.session(
            payment, status='open', payment_status='unpaid', url=current_url,
        )
        repeat = self.client.post(self.orders_url, {'method': 'visa'}, format='json')
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.data['checkout_url'], current_url)
        self.sessions.retrieve.assert_called_once_with(payment.provider_payment_id)
        self.sessions.create.assert_called_once()
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 6)
        self.assertEqual(self.client.get(self.cart_url).data['stripe_checkout']['order_id'], payment.order_id)
        self.assertEqual(self.client.patch(
            f'{self.cart_url}items/{self.item.pk}/', {'quantity': 1}, format='json',
        ).status_code, 400)
        self.assertEqual(self.client.post(self.orders_url, {'method': 'cash'}, format='json').status_code, 409)

    def test_checkout_replaces_an_expired_session_even_without_the_webhook(self):
        payment = self.checkout()
        self.sessions.retrieve.return_value = self.session(payment, status='expired', payment_status='unpaid')

        response = self.client.post(self.orders_url, {'method': 'visa'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        replacement = Payment.objects.get(order_id=response.data['id'])
        self.assertNotEqual(replacement.provider_payment_id, payment.provider_payment_id)
        self.assertEqual(response.data['checkout_url'], replacement.checkout_url)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(payment.order.stock_state, Order.StockState.RELEASED)
        self.assertEqual(replacement.order.stock_state, Order.StockState.RESERVED)
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 6)

    def test_failed_replacement_keeps_the_expired_session_closed(self):
        payment = self.checkout()
        self.sessions.retrieve.return_value = self.session(payment, status='expired', payment_status='unpaid')
        self.sessions.create.side_effect = stripe.APIConnectionError('offline')

        response = self.client.post(self.orders_url, {'method': 'visa'}, format='json')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(Payment.objects.count(), 1)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 8)
        cart = self.client.get(self.cart_url).data
        self.assertEqual(cart['item_count'], 2)
        self.assertIsNone(cart['stripe_checkout'])

    def test_switching_to_live_closes_pending_sandbox_checkout_without_touching_stock(self):
        with override_settings(STRIPE_SECRET_KEY='sk_test_local_fixture'):
            payment = self.checkout()

        url = f'{self.orders_url}{payment.order_id}/stripe/'
        response = self.client.post(url, {'action': 'cancel'}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], Payment.Status.FAILED)
        self.assertEqual(response.data['checkout_url'], '')
        self.sessions.retrieve.assert_not_called()
        self.sessions.expire.assert_not_called()
        payment.order.refresh_from_db()
        self.assertEqual(payment.order.status, Order.Status.CANCELLED)
        self.assertEqual(payment.order.stock_state, Order.StockState.UNTRACKED)
        cart = self.client.get(self.cart_url).data
        self.assertEqual(cart['item_count'], 2)
        self.assertIsNone(cart['stripe_checkout'])
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 8)

    def test_missing_live_session_remains_pending(self):
        payment = self.checkout()
        self.sessions.retrieve.side_effect = stripe.InvalidRequestError(
            'No such checkout session', param=None, code='resource_missing', http_status=404,
        )
        response = self.client.post(f'{self.orders_url}{payment.order_id}/stripe/', {'action': 'cancel'}, format='json')

        self.assertEqual(response.status_code, 503)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.order.stock_state, Order.StockState.RESERVED)
        self.sessions.expire.assert_not_called()

    def test_repeat_checkout_reports_completed_payment_without_creating_another(self):
        payment = self.checkout()
        self.sessions.retrieve.return_value = self.session(payment)

        response = self.client.post(self.orders_url, {'method': 'visa'}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['id'], payment.order_id)
        self.assertEqual(response.data['checkout_url'], '')
        self.assertEqual(response.data['payments'][0]['status'], Payment.Status.CONFIRMED)
        self.sessions.create.assert_called_once()
        self.assertEqual(self.client.get(self.cart_url).data['item_count'], 0)

    def test_refresh_only_returns_a_link_while_the_session_is_open(self):
        payment = self.checkout()
        url = f'{self.orders_url}{payment.order_id}/stripe/'
        current_url = 'https://checkout.stripe.com/c/pay/cs_fixture_1#current'
        self.sessions.retrieve.return_value = self.session(
            payment, status='open', payment_status='unpaid', url=current_url,
        )
        self.assertEqual(self.client.post(url, {}, format='json').data['checkout_url'], current_url)

        self.sessions.retrieve.return_value = self.session(payment, payment_status='unpaid')
        for endpoint, body in ((url, {}), (self.orders_url, {'method': 'visa'})):
            response = self.client.post(endpoint, body, format='json')
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data['checkout_url'], '')
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.sessions.create.assert_called_once()

    @override_settings(STRIPE_SETTLEMENT_CURRENCY='eur')
    @patch('store.stripe_checkout.stripe_client')
    def test_international_checkout_uses_dynamic_methods_and_validates_the_settlement_amount(self, stripe_client):
        quote_api = stripe_client.return_value.raw_request
        quote_api.return_value.data = {
            'to_currency': 'eur', 'rates': {'mzn': {'rate_details': {'base_rate': 0.014}}},
        }
        options = self.client.get('/api/v1/payments/options/').data
        self.assertIn('stripe', options['methods'])
        self.assertIn('visa', options['methods'])
        payment = self.checkout('stripe')
        self.assertEqual((payment.currency, payment.amount), ('MZN', Decimal('246.90')))
        self.assertEqual((payment.checkout_currency, payment.checkout_amount_minor), ('eur', 346))
        quote_api.assert_called_once_with(
            'post', '/v1/fx_quotes', stripe_version=stripe_checkout.FX_QUOTES_API_VERSION,
            from_currencies=['mzn'], to_currency='eur', lock_duration='none',
        )
        params = self.sessions.create.call_args.args[0]
        self.assertNotIn('payment_method_types', params)
        self.assertEqual(params['adaptive_pricing'], {'enabled': True})
        self.assertEqual(params['line_items'], [{
            'quantity': 2,
            'price_data': {'currency': 'eur', 'unit_amount': 173, 'product_data': {'name': 'Casaco'}},
        }])
        self.sessions.retrieve.return_value = self.session(
            payment, status='open', payment_status='unpaid', url=payment.checkout_url,
        )
        self.assertEqual(self.client.post(self.orders_url, {'method': 'stripe'}, format='json').status_code, 200)
        self.assertEqual(self.client.post(self.orders_url, {'method': 'visa'}, format='json').status_code, 409)
        quote_api.assert_called_once()
        self.sessions.create.assert_called_once()

        event = 'checkout.session.completed'
        self.assertEqual(self.webhook(event, self.session(payment, amount_total=345)).status_code, 400)
        self.assertEqual(self.webhook(event, self.session(payment, payment_status='unpaid')).status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        with override_settings(STRIPE_SETTLEMENT_CURRENCY='usd'):
            self.assertEqual(self.webhook(
                'checkout.session.async_payment_succeeded',
                self.session(payment, presentment_details={'presentment_currency': 'usd', 'presentment_amount': 399}),
            ).status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)
        self.assertEqual(payment.order.status, Order.Status.PROCESSING)

    @override_settings(STRIPE_SETTLEMENT_CURRENCY='eur')
    @patch('store.stripe_checkout.stripe_client')
    def test_quote_failure_preserves_the_cart_and_the_mzn_checkout(self, stripe_client):
        stripe_client.return_value.raw_request.side_effect = stripe.APIConnectionError('offline')
        response = self.client.post(self.orders_url, {'method': 'stripe'}, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Order.objects.exists())
        self.sessions.create.assert_not_called()
        self.item.product.refresh_from_db()
        self.assertEqual(self.item.product.stock, 8)
        self.assertEqual(self.checkout().checkout_currency, 'mzn')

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

    def test_webhook_accepts_sessions_created_before_checkout_amounts_were_stored(self):
        payment = self.checkout()
        payment.checkout_currency = ''
        payment.checkout_amount_minor = None
        payment.save(update_fields=('checkout_currency', 'checkout_amount_minor'))
        self.assertEqual(self.webhook('checkout.session.completed', self.session(payment)).status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)

    def test_cancel_expires_remote_session_and_keeps_cart_items(self):
        payment = self.checkout()
        self.sessions.retrieve.return_value = self.session(payment, status='open', payment_status='unpaid')
        self.sessions.expire.return_value = self.session(payment, status='expired', payment_status='unpaid')
        response = self.client.post(f'{self.orders_url}{payment.order_id}/stripe/', {'action': 'cancel'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], Payment.Status.FAILED)
        self.assertEqual(response.data['checkout_url'], '')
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
        self.assertEqual(response.data['checkout_url'], '')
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
