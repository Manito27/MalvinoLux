from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    AdminCategoryViewSet,
    AdminCustomerViewSet,
    AdminOrderViewSet,
    AdminPaymentViewSet,
    AdminProductViewSet,
    CategoryViewSet,
    CartItemViewSet,
    CheckoutOrdersView,
    CurrentAccountView,
    CurrentCartView,
    CustomerOrderInvoiceView,
    CustomerRegistrationView,
    HealthCheckView,
    LoginView,
    LogoutView,
    PaymentOptionsView,
    PaySuiteWebhookView,
    ProductViewSet,
    StripeOrderPaymentView,
    StripeWebhookView,
)


router = DefaultRouter()
router.register('categories', CategoryViewSet, basename='category')
router.register('products', ProductViewSet, basename='product')
router.register('cart/items', CartItemViewSet, basename='cart-item')
router.register('admin/categories', AdminCategoryViewSet, basename='admin-category')
router.register('admin/products', AdminProductViewSet, basename='admin-product')
router.register('admin/customers', AdminCustomerViewSet, basename='admin-customer')
router.register('admin/orders', AdminOrderViewSet, basename='admin-order')
router.register('admin/payments', AdminPaymentViewSet, basename='admin-payment')

urlpatterns = [
    path('health/', HealthCheckView.as_view(), name='api-health'),
    path('auth/register/', CustomerRegistrationView.as_view(), name='customer-register'),
    path('auth/login/', LoginView.as_view(), name='login'),
    path('auth/logout/', LogoutView.as_view(), name='logout'),
    path('auth/me/', CurrentAccountView.as_view(), name='current-account'),
    path('cart/', CurrentCartView.as_view(), name='current-cart'),
    path('orders/', CheckoutOrdersView.as_view(), name='customer-orders'),
    path('orders/<int:order_id>/invoice/', CustomerOrderInvoiceView.as_view(), name='customer-order-invoice'),
    path('orders/<int:order_id>/stripe/', StripeOrderPaymentView.as_view(), name='stripe-order-payment'),
    path('payments/options/', PaymentOptionsView.as_view(), name='payment-options'),
    path('payments/paysuite/webhook/', PaySuiteWebhookView.as_view(), name='paysuite-webhook'),
    path('payments/stripe/webhook/', StripeWebhookView.as_view(), name='stripe-webhook'),
    path('', include(router.urls)),
]
