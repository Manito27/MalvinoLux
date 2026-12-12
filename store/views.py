import json
import logging
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import stripe
from django.http import HttpResponse
from django.db import transaction
from django.conf import settings
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.generics import RetrieveAPIView
from rest_framework.permissions import AllowAny, BasePermission, IsAdminUser, IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet, ReadOnlyModelViewSet
from rest_framework.decorators import action

from . import stripe_checkout
from .fulfillment import (
    MANUAL_PAYMENT_METHODS,
    approve_manual_payment,
    cancel_unpaid_order,
    confirm_payment,
    fail_payment,
)
from .models import Cart, CartItem, Category, Customer, Order, OrderItem, Payment, Product
from .paysuite import PAYSUITE_METHODS, PaySuiteError, create_payment_request, is_paysuite_configured, is_valid_webhook_signature
from .receipts import build_payment_invoice
from .serializers import (
    CartItemSerializer,
    CartSerializer,
    CategorySerializer,
    CustomerRegistrationSerializer,
    CustomerSerializer,
    LoginSerializer,
    OrderCheckoutSerializer,
    OrderSerializer,
    PaymentSerializer,
    ProductSerializer,
    get_user_role,
)

logger = logging.getLogger(__name__)
MAX_ORDER_TOTAL = Decimal('9999999999.99')

TEST_PAYMENT_METHODS = (
    Payment.Method.MBWAY,
    Payment.Method.PAYPAL,
    Payment.Method.APPLE_PAY,
)


class PDFRenderer(BaseRenderer):
    media_type = 'application/pdf'
    format = 'pdf'
    charset = None
    render_style = 'binary'

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if data is None:
            return b''
        if isinstance(data, bytes):
            return data
        if isinstance(data, bytearray):
            return bytes(data)
        return json.dumps(data, ensure_ascii=False).encode('utf-8')


class IsStoreCustomer(BasePermission):
    message = 'Esta ação está disponível apenas para clientes.'

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return not request.user.is_staff and hasattr(request.user, 'store_customer')


def get_customer(user):
    try:
        return user.store_customer
    except Customer.DoesNotExist as error:
        raise NotFound('Não existe um perfil de cliente para esta conta.') from error


def get_active_cart(customer):
    carts = Cart.objects.filter(customer=customer, status=Cart.Status.ACTIVE).order_by('-updated_at', '-pk')
    cart = carts.first()
    if cart is not None:
        return cart
    with transaction.atomic():
        Customer.objects.select_for_update().get(pk=customer.pk)
        return carts.first() or Cart.objects.create(customer=customer)


def require_editable_cart(cart):
    if stripe_checkout.pending_payment(cart):
        raise ValidationError({'detail': 'Conclui ou cancela o pagamento Stripe antes de alterar o saco.'})


def get_account_data(user):
    role = get_user_role(user)
    if role == 'customer':
        data = CustomerSerializer(user.store_customer).data
    else:
        data = {
            'id': user.pk,
            'name': user.get_full_name() or user.email or user.get_username(),
            'email': user.email,
            'contact': '',
        }
    data['role'] = role
    return data


class HealthCheckView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({'status': 'ok', 'service': 'Malvino Luxe API'})


class PaymentOptionsView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        paysuite_enabled = is_paysuite_configured()
        stripe_enabled = stripe_checkout.is_configured()
        methods = list(MANUAL_PAYMENT_METHODS)
        if not settings.STORE_BANK_TRANSFER_ACCOUNT:
            methods.remove(Payment.Method.BANK_TRANSFER)
        if paysuite_enabled:
            methods.extend(PAYSUITE_METHODS)
        if stripe_enabled:
            methods.append(Payment.Method.VISA)
            if stripe_checkout.localization_enabled():
                methods.append(Payment.Method.STRIPE)
        if settings.PAYMENTS_TEST_MODE:
            methods.extend(TEST_PAYMENT_METHODS)
        return Response({
            'phone_transfer_number': settings.STORE_PAYMENT_PHONE,
            'bank_transfer_account': settings.STORE_BANK_TRANSFER_ACCOUNT,
            'test_mode': settings.PAYMENTS_TEST_MODE,
            'test_methods_enabled': settings.PAYMENTS_TEST_MODE,
            'paysuite_enabled': paysuite_enabled,
            'stripe_enabled': stripe_enabled,
            'stripe_test_mode': stripe_enabled and stripe_checkout.is_test_mode(),
            'methods': methods,
        })


class CategoryViewSet(ReadOnlyModelViewSet):
    queryset = Category.objects.filter(is_active=True)
    serializer_class = CategorySerializer
    permission_classes = [AllowAny]


class ProductViewSet(ReadOnlyModelViewSet):
    serializer_class = ProductSerializer
    permission_classes = [AllowAny]
    search_fields = ('name', 'description', 'category__name')
    ordering_fields = ('name', 'price', 'created_at')
    ordering = ('name',)

    def get_queryset(self):
        queryset = Product.objects.filter(is_active=True, category__is_active=True).select_related('category')
        category = self.request.query_params.get('category')
        if category:
            queryset = queryset.filter(category__slug=category)
        return queryset


class AdminCategoryViewSet(viewsets.ModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [IsAdminUser]
    search_fields = ('name',)
    ordering_fields = ('name', 'created_at')


class AdminProductViewSet(viewsets.ModelViewSet):
    queryset = Product.objects.select_related('category').all()
    serializer_class = ProductSerializer
    permission_classes = [IsAdminUser]
    search_fields = ('name', 'description', 'category__name')
    ordering_fields = ('name', 'price', 'stock', 'created_at')

    @transaction.atomic
    def perform_update(self, serializer):
        instance = Product.objects.select_for_update().get(pk=serializer.instance.pk)
        expected_stock = serializer.validated_data.pop('expected_stock', None)
        if 'stock' in serializer.validated_data and expected_stock is not None and expected_stock != instance.stock:
            raise ValidationError({'stock': 'O stock foi alterado. Atualiza o artigo antes de ajustar a quantidade.'})
        serializer.instance = instance
        super().perform_update(serializer)

    @transaction.atomic
    def perform_destroy(self, instance):
        instance = Product.objects.select_for_update().get(pk=instance.pk)
        if instance.order_items.filter(order__stock_state=Order.StockState.RESERVED).exists():
            raise ValidationError({'detail': 'Este artigo tem stock reservado. Fecha as encomendas pendentes antes de o apagar.'})
        # Remove saved basket lines first; completed orders retain their snapshot
        # through OrderItem.product_name and OrderItem.unit_price.
        image_name = instance.image.name if instance.image else None
        image_storage = instance.image.storage if instance.image else None
        instance.cart_items.all().delete()
        instance.delete()
        if image_name:
            transaction.on_commit(lambda: image_storage.delete(image_name))


class AdminCustomerViewSet(ReadOnlyModelViewSet):
    queryset = Customer.objects.select_related('user').all()
    serializer_class = CustomerSerializer
    permission_classes = [IsAdminUser]
    search_fields = ('name', 'contact', 'user__email')
    ordering_fields = ('name', 'created_at')


class AdminOrderViewSet(viewsets.ModelViewSet):
    queryset = Order.objects.select_related('customer__user').prefetch_related('items', 'payments').all()
    serializer_class = OrderSerializer
    permission_classes = [IsAdminUser]
    http_method_names = ('get', 'patch', 'head', 'options')
    search_fields = ('order_number', 'customer__name', 'customer__user__email')
    ordering_fields = ('created_at', 'total', 'status')

    @transaction.atomic
    def perform_update(self, serializer):
        order = Order.objects.select_for_update().get(pk=serializer.instance.pk)
        serializer.instance = order
        next_status = serializer.validated_data.get('status', order.status)
        if next_status != order.status:
            if order.status == Order.Status.CANCELLED:
                raise ValidationError({'detail': 'As encomendas canceladas ficam encerradas.'})
            confirmed = order.payments.filter(status=Payment.Status.CONFIRMED).exists()
            if next_status == Order.Status.CANCELLED:
                if confirmed:
                    raise ValidationError({'detail': 'A encomenda tem um pagamento confirmado. O cancelamento exige a reconciliação do reembolso.'})
                pending = order.payments.filter(status=Payment.Status.PENDING)
                if pending.exclude(provider='manual', method__in=MANUAL_PAYMENT_METHODS).exists():
                    raise ValidationError({'detail': 'Aguarda a confirmação ou o cancelamento do pagamento online.'})
                pending.update(
                    status=Payment.Status.FAILED, failure_reason='Encomenda cancelada pelo administrador.',
                    paid_at=None, updated_at=timezone.now(),
                )
                cancel_unpaid_order(order)
            elif next_status != Order.Status.PENDING and not confirmed:
                raise ValidationError({'detail': 'Confirma o pagamento antes de avançar a encomenda.'})
        super().perform_update(serializer)


class AdminPaymentViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Payment.objects.select_related('order__customer__user').all()
    serializer_class = PaymentSerializer
    permission_classes = [IsAdminUser]
    http_method_names = ('get', 'post', 'head', 'options')
    search_fields = ('reference', 'order__order_number', 'order__customer__name')
    ordering_fields = ('created_at', 'amount', 'status')

    @action(detail=True, methods=['post'], url_path='approve-cash')
    def approve_cash(self, request, pk=None):
        payment = approve_manual_payment(self.get_object())
        return Response(PaymentSerializer(payment).data)

    @action(detail=True, methods=['post'], url_path='approve-manual')
    def approve_manual(self, request, pk=None):
        return self.approve_cash(request, pk)


class CustomerRegistrationView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = CustomerRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        customer = serializer.save()
        token, _ = Token.objects.get_or_create(user=customer.user)
        return Response(
            {
                'token': token.key,
                'token_type': 'Token',
                'account': get_account_data(customer.user),
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data['user']
        token, _ = Token.objects.get_or_create(user=user)
        return Response({
            'token': token.key,
            'token_type': 'Token',
            'account': get_account_data(user),
        })


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if isinstance(request.auth, Token):
            request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CurrentAccountView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(get_account_data(request.user))


class CurrentCartView(RetrieveAPIView):
    serializer_class = CartSerializer
    permission_classes = [IsAuthenticated, IsStoreCustomer]

    def get_object(self):
        customer = Customer.objects.select_for_update().get(pk=get_customer(self.request.user).pk)
        return get_active_cart(customer)

    @transaction.atomic
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class CartItemViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    GenericViewSet,
):
    serializer_class = CartItemSerializer
    permission_classes = [IsAuthenticated, IsStoreCustomer]
    http_method_names = ('get', 'post', 'patch', 'delete', 'head', 'options')

    def get_cart(self):
        if not hasattr(self, 'cart'):
            self.cart = get_active_cart(get_customer(self.request.user))
        return self.cart

    def lock_editable_cart(self):
        Customer.objects.select_for_update().get(pk=get_customer(self.request.user).pk)
        require_editable_cart(self.get_cart())

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        self.lock_editable_cart()
        return super().create(request, *args, **kwargs)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        self.lock_editable_cart()
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        self.lock_editable_cart()
        return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        return CartItem.objects.filter(cart=self.get_cart()).select_related('product', 'product__category')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['cart'] = self.get_cart()
        return context

    def perform_create(self, serializer):
        cart = self.get_cart()
        product = serializer.validated_data['product']
        quantity = serializer.validated_data['quantity']
        existing = CartItem.objects.filter(cart=cart, product=product).first()

        if existing:
            if existing.quantity + quantity > product.stock:
                raise ValidationError({'quantity': 'A quantidade pedida excede o stock disponível.'})
            existing.quantity += quantity
            existing.save(update_fields=('quantity', 'updated_at'))
            serializer.instance = existing
            return

        serializer.save(cart=cart)

    def perform_update(self, serializer):
        product = serializer.instance.product
        quantity = serializer.validated_data.get('quantity', serializer.instance.quantity)
        if quantity > product.stock:
            raise ValidationError({'quantity': 'A quantidade pedida excede o stock disponível.'})
        serializer.save()


class CustomerOrdersView(APIView):
    permission_classes = [IsAuthenticated, IsStoreCustomer]

    def get(self, request):
        customer = get_customer(request.user)
        orders = Order.objects.filter(customer=customer).prefetch_related('items', 'payments').order_by('-created_at')
        return Response(OrderSerializer(orders, many=True).data)

    def post(self, request):
        if settings.PAYMENTS_TEST_MODE:
            checkout = OrderCheckoutSerializer(data=request.data)
            checkout.is_valid(raise_exception=True)
            if checkout.validated_data['method'] != Payment.Method.PHONE_TRANSFER:
                return Response(
                    {'detail': 'O modo de teste esta disponivel apenas para transferencia por telefone.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            customer = get_customer(request.user)
            cart = get_active_cart(customer)
            with transaction.atomic():
                cart_items = list(
                    CartItem.objects.select_for_update()
                    .filter(cart=cart)
                    .select_related('product')
                )
                if not cart_items:
                    raise ValidationError({'detail': 'O saco de compras esta vazio.'})

                unavailable = [
                    {'product': item.product.name, 'available': item.product.stock, 'requested': item.quantity}
                    for item in cart_items
                    if item.quantity > item.product.stock or not item.product.is_active
                ]
                if unavailable:
                    raise ValidationError({'items': unavailable, 'detail': 'Revê os artigos e o stock no teu saco.'})

                subtotal = cart.subtotal
                order = Order.objects.create(
                    customer=customer,
                    order_number=f"ML-{timezone.now():%y%m%d}-{uuid4().hex[:6].upper()}",
                    status=Order.Status.PENDING,
                    subtotal=subtotal,
                    delivery_fee=0,
                    total=subtotal,
                    notes='Pagamento simulado em modo de teste.',
                )
                OrderItem.objects.bulk_create([
                    OrderItem(
                        order=order,
                        product=item.product,
                        product_name=item.product.name,
                        quantity=item.quantity,
                        unit_price=item.product.price,
                    )
                    for item in cart_items
                ])
                Payment.objects.create(
                    order=order,
                    reference=f"MLT-{uuid4().hex[:12].upper()}",
                    method=Payment.Method.PHONE_TRANSFER,
                    amount=order.total,
                    status=Payment.Status.TEST_PAID,
                    paid_at=timezone.now(),
                )
                cart.status = Cart.Status.CONVERTED
                cart.save(update_fields=('status', 'updated_at'))

            order = Order.objects.select_related('customer__user').prefetch_related('items', 'payments').get(pk=order.pk)
            return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)

        return Response(
            {'detail': 'O provedor de pagamento ainda nao esta ligado. Nenhuma encomenda foi criada.'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


class CheckoutOrdersView(APIView):
    permission_classes = [IsAuthenticated, IsStoreCustomer]

    def get(self, request):
        customer = get_customer(request.user)
        orders = Order.objects.filter(customer=customer).prefetch_related('items', 'payments').order_by('-created_at')
        return Response(OrderSerializer(orders, many=True).data)

    @transaction.atomic
    def create_order(self, customer, cart, checkout_data):
        cart_items = list(CartItem.objects.filter(cart=cart))
        if not cart_items:
            raise ValidationError({'detail': 'O saco de compras está vazio.'})

        products = {
            product.pk: product for product in Product.objects.select_for_update(of=('self',))
            .filter(pk__in=[item.product_id for item in cart_items]).select_related('category').order_by('pk')
        }
        if any(item.product_id not in products for item in cart_items):
            raise ValidationError({'detail': 'Um artigo foi removido do catálogo. Atualiza o teu saco.'})
        for item in cart_items:
            item.product = products[item.product_id]
        unavailable = [
            {'product': item.product.name, 'available': item.product.stock, 'requested': item.quantity}
            for item in cart_items
            if item.quantity > item.product.stock or not item.product.is_active or not item.product.category.is_active
        ]
        if unavailable:
            raise ValidationError({'items': unavailable, 'detail': 'Revê os artigos e o stock no teu saco.'})

        method = checkout_data['method']
        is_test_payment = method in TEST_PAYMENT_METHODS
        is_stripe_payment = method in stripe_checkout.METHODS
        reserves_stock = not (is_test_payment or (is_stripe_payment and stripe_checkout.is_test_mode()))
        if is_test_payment:
            provider = 'test'
            payment_status = Payment.Status.TEST_PAID
            paid_at = timezone.now()
            reference_prefix = 'MLT-'
        else:
            provider = 'manual'
            if is_stripe_payment:
                provider = stripe_checkout.PROVIDER
            elif method in PAYSUITE_METHODS:
                provider = 'paysuite'
            payment_status = Payment.Status.PENDING
            paid_at = None
            reference_prefix = 'ML'

        subtotal = sum(item.line_total for item in cart_items)
        if subtotal > MAX_ORDER_TOTAL:
            raise ValidationError({'detail': 'O total excede o limite de uma encomenda. Reduz a quantidade de artigos.'})
        if is_stripe_payment and (subtotal <= 0 or len(cart_items) > 100):
            raise ValidationError({'detail': 'O pagamento Stripe requer um total positivo e até 100 artigos distintos.'})
        order = Order.objects.create(
            customer=customer,
            order_number=f"ML{timezone.now():%y%m%d}{uuid4().hex[:16].upper()}",
            status=Order.Status.PENDING,
            stock_state=Order.StockState.RESERVED if reserves_stock else Order.StockState.UNTRACKED,
            subtotal=subtotal,
            delivery_fee=0,
            total=subtotal,
            notes=(
                f'Pagamento simulado em modo de teste: {method}.'
                if is_test_payment
                else checkout_data.get('notes', '')
            ),
        )
        order_items = OrderItem.objects.bulk_create([
            OrderItem(
                order=order,
                product=item.product,
                product_name=item.product.name,
                quantity=item.quantity,
                unit_price=item.product.price,
            )
            for item in cart_items
        ])
        if reserves_stock:
            now = timezone.now()
            for item in cart_items:
                item.product.stock -= item.quantity
                item.product.updated_at = now
            Product.objects.bulk_update(products.values(), ('stock', 'updated_at'))
        payment = Payment.objects.create(
            order=order,
            checkout_cart=cart if is_stripe_payment else None,
            reference=f"{reference_prefix}{uuid4().hex[:18].upper()}",
            method=method,
            provider=provider,
            amount=order.total,
            status=payment_status,
            paid_at=paid_at,
        )

        if is_stripe_payment:
            session = stripe_checkout.create_checkout_session(payment, order, order_items)
            payment.provider_payment_id = session['id']
            payment.checkout_url = session['url']
            payment.save(update_fields=(
                'provider_payment_id', 'checkout_url', 'checkout_amount_minor', 'checkout_currency', 'updated_at',
            ))
            return order, payment

        if method in PAYSUITE_METHODS:
            provider_data = create_payment_request(payment, order)
            payment.provider_payment_id = provider_data['id']
            payment.checkout_url = provider_data['checkout_url']
            payment.save(update_fields=('provider_payment_id', 'checkout_url', 'updated_at'))

        cart.status = Cart.Status.CONVERTED
        cart.save(update_fields=('status', 'updated_at'))
        return order, payment

    def post(self, request):
        checkout = OrderCheckoutSerializer(data=request.data)
        checkout.is_valid(raise_exception=True)
        method = checkout.validated_data['method']
        if method in stripe_checkout.METHODS and not stripe_checkout.is_configured():
            return Response(
                {'detail': 'O pagamento por Stripe ainda não está configurado.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if method == Payment.Method.STRIPE and not stripe_checkout.localization_enabled():
            return Response(
                {'detail': 'O pagamento internacional ainda não está configurado.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if method in TEST_PAYMENT_METHODS and not settings.PAYMENTS_TEST_MODE:
            return Response(
                {'detail': 'Este método só está disponível em modo de teste.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if method == Payment.Method.BANK_TRANSFER and not settings.STORE_BANK_TRANSFER_ACCOUNT:
            raise ValidationError({'detail': 'A transferência bancária está indisponível.'})
        if method not in (*MANUAL_PAYMENT_METHODS, *TEST_PAYMENT_METHODS, *PAYSUITE_METHODS, *stripe_checkout.METHODS):
            raise ValidationError({'method': 'Escolhe um método disponível no checkout.'})

        customer = get_customer(request.user)
        with transaction.atomic():
            customer = Customer.objects.select_for_update().get(pk=customer.pk)
            cart = get_active_cart(customer)
            payment = stripe_checkout.pending_payment(cart)
            try:
                if payment:
                    payment, checkout_url = stripe_checkout.reconcile_payment(payment)
                    if payment.status == Payment.Status.FAILED:
                        payment = None
                    elif payment.status == Payment.Status.PENDING and method != payment.method:
                        return Response(
                            {'detail': 'Conclui ou cancela o pagamento Stripe antes de escolher outro método.'},
                            status=status.HTTP_409_CONFLICT,
                        )
                created = payment is None
                if created:
                    order, payment = self.create_order(customer, cart, checkout.validated_data)
                    checkout_url = payment.checkout_url
                else:
                    order = payment.order
            except ValidationError as error:
                return Response(error.detail, status=error.status_code)
            except (PaySuiteError, stripe_checkout.StripeCheckoutError) as error:
                return Response({'detail': str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        order = Order.objects.select_related('customer__user').prefetch_related('items', 'payments').get(pk=order.pk)
        response_data = OrderSerializer(order).data
        response_data['checkout_url'] = checkout_url
        response_data['requires_admin_approval'] = payment.method in MANUAL_PAYMENT_METHODS
        return Response(response_data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class StripeOrderPaymentView(APIView):
    permission_classes = [IsAuthenticated, IsStoreCustomer]

    def post(self, request, order_id):
        checkout_action = request.data.get('action', 'refresh')
        if checkout_action not in ('refresh', 'cancel'):
            raise ValidationError({'action': 'Escolhe refresh ou cancel.'})
        payment = Payment.objects.select_related('order').filter(
            order_id=order_id, order__customer=get_customer(request.user), provider=stripe_checkout.PROVIDER,
        ).first()
        if payment is None:
            raise NotFound('O pagamento Stripe desta encomenda não foi encontrado.')
        try:
            payment, checkout_url = stripe_checkout.reconcile_payment(payment, cancel=checkout_action == 'cancel')
        except stripe_checkout.StripeCheckoutError as error:
            return Response({'detail': str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        response_data = PaymentSerializer(payment).data
        response_data['checkout_url'] = checkout_url
        return Response(response_data)


class StripeWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if not settings.STRIPE_WEBHOOK_SECRET:
            return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            event = stripe.Webhook.construct_event(
                request.body, request.headers.get('Stripe-Signature', ''), settings.STRIPE_WEBHOOK_SECRET,
            )
        except (ValueError, stripe.SignatureVerificationError):
            return Response({'detail': 'Evento ou assinatura Stripe inválidos.'}, status=status.HTTP_400_BAD_REQUEST)

        if event.type in stripe_checkout.SESSION_EVENTS:
            session = event.data.object
            payment = Payment.objects.select_related('order').filter(
                provider=stripe_checkout.PROVIDER,
                reference=session.get('client_reference_id'),
                provider_payment_id=session.get('id'),
            ).first()
            if payment:
                try:
                    stripe_checkout.apply_checkout_session(payment, session, event_type=event.type)
                except stripe_checkout.StripeCheckoutError as error:
                    return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'status': 'ok'})


class PaySuiteWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @transaction.atomic
    def post(self, request):
        signature = request.headers.get('X-Signature', '')
        if not is_valid_webhook_signature(request.body, signature):
            return Response({'detail': 'Assinatura inválida.'}, status=status.HTTP_401_UNAUTHORIZED)

        try:
            payload = json.loads(request.body.decode('utf-8'), parse_float=Decimal)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return Response({'detail': 'Payload inválido.'}, status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(payload, dict):
            raise ValidationError({'detail': 'Payload PaySuite inválido.'})
        event = payload.get('event')
        if event not in ('payment.success', 'payment.failed'):
            return Response({'status': 'ignored'})
        data = payload.get('data')
        if not isinstance(data, dict):
            raise ValidationError({'detail': 'Dados PaySuite inválidos.'})
        provider_payment_id = str(data.get('id') or '').strip()
        reference = str(data.get('reference') or '').strip()
        if not provider_payment_id or len(provider_payment_id) > 100 or not reference:
            raise ValidationError({'detail': 'Identificadores PaySuite inválidos.'})
        payment = Payment.objects.filter(provider='paysuite', reference=reference).first()
        if payment is None:
            return Response({'status': 'ignored'})
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        payment.refresh_from_db()
        payment.order = order
        try:
            amount = Decimal(str(data.get('amount')))
        except InvalidOperation as error:
            raise ValidationError({'detail': 'Valor PaySuite inválido.'}) from error
        currency = str(data.get('currency') or payment.currency).upper()
        if (
            (payment.provider_payment_id and payment.provider_payment_id != provider_payment_id)
            or not amount.is_finite() or amount != payment.amount or currency != payment.currency
        ):
            logger.warning('Evento PaySuite divergente para o pagamento %s.', payment.pk)
            raise ValidationError({'detail': 'O evento PaySuite não corresponde ao pagamento.'})

        if payment.status != Payment.Status.PENDING:
            if event == 'payment.success' and payment.status == Payment.Status.FAILED:
                logger.warning('Confirmação PaySuite recebida para o pagamento encerrado %s.', payment.pk)
                return Response({'detail': 'O pagamento encerrado requer verificação.'}, status=status.HTTP_409_CONFLICT)
            return Response({'status': 'ok'})
        if not payment.provider_payment_id:
            payment.provider_payment_id = provider_payment_id
            payment.save(update_fields=('provider_payment_id', 'updated_at'))
        if event == 'payment.success':
            confirm_payment(payment)
        else:
            reason = str(
                data.get('message') or data.get('reason') or data.get('error') or 'Pagamento rejeitado pelo PaySuite.'
            )[:5000]
            fail_payment(payment, reason)

        return Response({'status': 'ok'})


class CustomerOrderInvoiceView(APIView):
    permission_classes = [IsAuthenticated]
    renderer_classes = [JSONRenderer, PDFRenderer]

    def get(self, request, order_id):
        order = Order.objects.select_related('customer__user').prefetch_related('items').filter(pk=order_id).first()
        if order is None:
            raise NotFound('A encomenda nao foi encontrada.')

        if not request.user.is_staff:
            try:
                customer = request.user.store_customer
            except Customer.DoesNotExist as error:
                raise NotFound('A encomenda nao foi encontrada.') from error
            if order.customer_id != customer.pk:
                raise NotFound('A encomenda nao foi encontrada.')

        payment = order.payments.filter(
            status__in=(Payment.Status.CONFIRMED, Payment.Status.TEST_PAID),
            paid_at__isnull=False,
        ).order_by('-paid_at').first()
        if payment is None:
            return Response(
                {'detail': 'A factura fica disponivel depois da confirmacao do pagamento.'},
                status=status.HTTP_409_CONFLICT,
            )

        response = HttpResponse(build_payment_invoice(order, payment), content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="factura-{order.order_number}.pdf"'
        response['Cache-Control'] = 'private, no-store'
        return response
