import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient, APITestCase, APITransactionTestCase

from .models import Cart, CartItem, Category, Customer, Order, Payment, Product


ORDERS_URL = '/api/v1/orders/'
PAYSUITE_WEBHOOK_URL = '/api/v1/payments/paysuite/webhook/'
PAYSUITE_SECRET = 'fixture-webhook-secret'


def create_buyer(name, product, quantity=1):
    user = get_user_model().objects.create_user(username=name, email=f'{name}@example.com')
    customer = Customer.objects.create(user=user, name=name, contact='')
    cart = Cart.objects.create(customer=customer)
    CartItem.objects.create(cart=cart, product=product, quantity=quantity)
    return user


class OrderInventoryTests(APITestCase):
    def setUp(self):
        self.product = Product.objects.create(
            name='Casaco', category=Category.objects.create(name='Coleção'), price=Decimal('500.00'), stock=2,
        )
        self.buyer = create_buyer('buyer', self.product)
        self.client.force_authenticate(self.buyer)
        staff_user = get_user_model().objects.create_user(username='staff', is_staff=True)
        self.staff = APIClient()
        self.staff.force_authenticate(staff_user)

    def checkout(self, method='cash'):
        response = self.client.post(ORDERS_URL, {'method': method}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return Order.objects.get(pk=response.data['id'])

    def assert_stock(self, expected):
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, expected)

    def test_manual_cancel_releases_stock_once_and_prevents_approval(self):
        order = self.checkout()
        payment = order.payments.get()
        order_url = f'/api/v1/admin/orders/{order.pk}/'
        self.assert_stock(1)
        self.assertEqual(order.stock_state, Order.StockState.RESERVED)
        self.assertEqual(self.staff.patch(order_url, {'status': 'shipped'}, format='json').status_code, 400)
        for _ in range(2):
            self.assertEqual(self.staff.patch(order_url, {'status': 'cancelled'}, format='json').status_code, 200)
        self.assert_stock(2)
        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(order.stock_state, Order.StockState.RELEASED)
        self.assertEqual(payment.status, Payment.Status.FAILED)
        approval = self.staff.post(f'/api/v1/admin/payments/{payment.pk}/approve-manual/')
        self.assertEqual(approval.status_code, 400)

    def test_manual_payment_approval_is_repeatable_without_double_stock_movement(self):
        order = self.checkout()
        payment = order.payments.get()
        self.assertEqual((order.currency, payment.currency), ('EUR', 'EUR'))
        approval_url = f'/api/v1/admin/payments/{payment.pk}/approve-manual/'
        first = self.staff.post(approval_url)
        second = self.staff.post(approval_url)
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual(first.data['paid_at'], second.data['paid_at'])
        self.assert_stock(1)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PROCESSING)
        self.assertEqual(order.stock_state, Order.StockState.SOLD)
        response = self.staff.patch(f'/api/v1/admin/orders/{order.pk}/', {'status': 'cancelled'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_cancel_of_legacy_order_without_reservation_does_not_increase_stock(self):
        order = self.checkout()
        Order.objects.filter(pk=order.pk).update(stock_state=Order.StockState.UNTRACKED)
        Product.objects.filter(pk=self.product.pk).update(stock=2)
        response = self.staff.patch(f'/api/v1/admin/orders/{order.pk}/', {'status': 'cancelled'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assert_stock(2)

    def test_database_default_allows_order_insert_from_previous_backend(self):
        order = self.checkout()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO store_order
                    (created_at, updated_at, customer_id, order_number, status, subtotal, delivery_fee, total, currency, notes)
                SELECT created_at, updated_at, customer_id, %s, status, subtotal, delivery_fee, total, currency, notes
                FROM store_order WHERE id = %s
                """,
                ['legacy-order-test', order.pk],
            )
        self.assertEqual(
            Order.objects.get(order_number='legacy-order-test').stock_state,
            Order.StockState.UNTRACKED,
        )

    def test_stale_stock_edit_and_deletion_cannot_overwrite_reservation(self):
        self.checkout()
        url = f'/api/v1/admin/products/{self.product.pk}/'
        self.assertEqual(self.staff.patch(url, {'stock': 3, 'expected_stock': 2}, format='json').status_code, 400)
        self.assertEqual(self.staff.delete(url).status_code, 400)
        self.assertEqual(self.staff.patch(url, {'is_active': False}, format='json').status_code, 200)
        self.assert_stock(1)

    def test_deactivated_category_blocks_catalogue_and_saved_cart_checkout(self):
        category = self.product.category
        category.is_active = False
        category.save(update_fields=('is_active',))
        self.assertEqual(APIClient().get('/api/v1/products/').data, [])
        self.assertEqual(self.client.post(ORDERS_URL, {'method': 'cash'}, format='json').status_code, 400)
        self.assert_stock(2)

    def notify_paysuite(self, payment, event, **changes):
        data = {
            'id': payment.provider_payment_id,
            'reference': payment.reference,
            'amount': str(payment.amount),
            **changes,
        }
        payload = json.dumps({'event': event, 'data': data}).encode()
        signature = hmac.new(PAYSUITE_SECRET.encode(), payload, hashlib.sha256).hexdigest()
        return APIClient().post(PAYSUITE_WEBHOOK_URL, payload, content_type='application/json', HTTP_X_SIGNATURE=signature)

    @override_settings(PAYSUITE_WEBHOOK_SECRET=PAYSUITE_SECRET, PAYSUITE_API_TOKEN='fixture-api-token')
    @patch('store.views.CURRENCY_CODE', 'MZN')
    def test_paysuite_checks_payment_identity_and_preserves_confirmation(self):
        with patch('store.views.create_payment_request', return_value={
            'id': 'paysuite-payment', 'checkout_url': 'https://provider.example/checkout',
        }):
            order = self.checkout('mpesa')
        payment = order.payments.get()
        for changes in ({'id': 'other-payment'}, {'amount': '499.99'}, {'currency': 'EUR'}):
            self.assertEqual(self.notify_paysuite(payment, 'payment.success', **changes).status_code, 400)
        self.assertEqual(self.notify_paysuite(payment, 'payment.success').status_code, 200)
        payment.refresh_from_db()
        paid_at = payment.paid_at
        self.assertIsNotNone(paid_at)
        self.assertEqual(self.notify_paysuite(payment, 'payment.success').status_code, 200)
        self.assertEqual(self.notify_paysuite(payment, 'payment.failed').status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)
        self.assertEqual(payment.paid_at, paid_at)
        self.assert_stock(1)

    @override_settings(PAYSUITE_WEBHOOK_SECRET=PAYSUITE_SECRET, PAYSUITE_API_TOKEN='fixture-api-token')
    @patch('store.views.CURRENCY_CODE', 'MZN')
    def test_paysuite_failure_releases_stock_once(self):
        with patch('store.views.create_payment_request', return_value={
            'id': 'paysuite-payment', 'checkout_url': 'https://provider.example/checkout',
        }):
            order = self.checkout('mpesa')
        payment = order.payments.get()
        for _ in range(2):
            self.assertEqual(self.notify_paysuite(payment, 'payment.failed').status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(order.stock_state, Order.StockState.RELEASED)
        self.assert_stock(2)


class ConcurrentCheckoutTests(APITransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_two_customers_cannot_reserve_the_same_last_unit(self):
        product = Product.objects.create(
            name='Último casaco', category=Category.objects.create(name='Coleção'), price=Decimal('500.00'), stock=1,
        )
        buyers = [create_buyer(name, product) for name in ('first', 'second')]
        barrier = Barrier(2, timeout=10)

        def reserve(user):
            try:
                client = APIClient()
                client.force_authenticate(user)
                barrier.wait()
                return client.post(ORDERS_URL, {'method': 'cash'}, format='json').status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, buyers))
        self.assertCountEqual(results, [201, 400])
        product.refresh_from_db()
        self.assertEqual(product.stock, 0)
        self.assertEqual(Order.objects.filter(stock_state=Order.StockState.RESERVED).count(), 1)
