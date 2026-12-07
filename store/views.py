import json
from uuid import uuid4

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

from .models import Cart, CartItem, Category, Customer, Order, OrderItem, Payment, Product
from .paysuite import PAYSUITE_METHODS, PaySuiteError, create_payment_request, is_valid_webhook_signature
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

MANUAL_PAYMENT_METHODS = (
    Payment.Method.BANK_TRANSFER,
    Payment.Method.CASH,
)

TEST_PAYMENT_METHODS = (
    Payment.Method.VISA,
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
    cart = Cart.objects.filter(customer=customer, status=Cart.Status.ACTIVE).order_by('-updated_at').first()
    if cart is None:
        cart = Cart.objects.create(customer=customer)
    return cart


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
        methods = [
            Payment.Method.MPESA,
            Payment.Method.EMOLA,
            Payment.Method.CREDIT_CARD,
            *MANUAL_PAYMENT_METHODS,
        ]
        if settings.PAYMENTS_TEST_MODE:
            methods.extend(TEST_PAYMENT_METHODS)
        return Response({
            'phone_transfer_number': settings.STORE_PAYMENT_PHONE,
            'bank_transfer_account': settings.STORE_BANK_TRANSFER_ACCOUNT,
            'test_mode': settings.PAYMENTS_TEST_MODE,
            'test_methods_enabled': settings.PAYMENTS_TEST_MODE,
            'paysuite_enabled': bool(settings.PAYSUITE_API_TOKEN),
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
        queryset = Product.objects.filter(is_active=True).select_related('category')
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
    def perform_destroy(self, instance):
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


class AdminPaymentViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Payment.objects.select_related('order__customer__user').all()
    serializer_class = PaymentSerializer
    permission_classes = [IsAdminUser]
    http_method_names = ('get', 'post', 'head', 'options')
    search_fields = ('reference', 'order__order_number', 'order__customer__name')
    ordering_fields = ('created_at', 'amount', 'status')

    @action(detail=True, methods=['post'], url_path='approve-cash')
    @transaction.atomic
    def approve_cash(self, request, pk=None):
        payment = self.get_object()
        if payment.method not in (Payment.Method.CASH, Payment.Method.BANK_TRANSFER):
            raise ValidationError({'detail': 'Apenas pagamentos manuais podem ser aprovados.'})
        if payment.status != Payment.Status.PENDING:
            raise ValidationError({'detail': 'Este pagamento já não está pendente.'})

        payment.status = Payment.Status.CONFIRMED
        payment.paid_at = timezone.now()
        payment.save(update_fields=('status', 'paid_at', 'updated_at'))
        if payment.order.status == Order.Status.PENDING:
            payment.order.status = Order.Status.PROCESSING
            payment.order.save(update_fields=('status', 'updated_at'))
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
        return get_active_cart(get_customer(self.request.user))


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
        return get_active_cart(get_customer(self.request.user))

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


class PaySuiteCustomerOrdersView(APIView):
    permission_classes = [IsAuthenticated, IsStoreCustomer]

    def get(self, request):
        customer = get_customer(request.user)
        orders = Order.objects.filter(customer=customer).prefetch_related('items', 'payments').order_by('-created_at')
        return Response(OrderSerializer(orders, many=True).data)

    def create_order(self, customer, checkout_data):
        cart = get_active_cart(customer)
        cart_items = list(
            CartItem.objects.select_for_update()
            .filter(cart=cart)
            .select_related('product')
        )
        if not cart_items:
            raise ValidationError({'detail': 'O saco de compras está vazio.'})

        unavailable = [
            {'product': item.product.name, 'available': item.product.stock, 'requested': item.quantity}
            for item in cart_items
            if item.quantity > item.product.stock or not item.product.is_active
        ]
        if unavailable:
            raise ValidationError({'items': unavailable, 'detail': 'Revê os artigos e o stock no teu saco.'})

        method = checkout_data['method']
        is_test_payment = method in TEST_PAYMENT_METHODS
        if is_test_payment:
            provider = 'test'
            payment_status = Payment.Status.TEST_PAID
            paid_at = timezone.now()
            reference_prefix = 'MLT-'
        else:
            provider = 'manual' if method in MANUAL_PAYMENT_METHODS else 'paysuite'
            payment_status = Payment.Status.PENDING
            paid_at = None
            reference_prefix = 'ML'

        subtotal = cart.subtotal
        order = Order.objects.create(
            customer=customer,
            order_number=f"ML{timezone.now():%y%m%d}{uuid4().hex[:6].upper()}",
            status=Order.Status.PENDING,
            subtotal=subtotal,
            delivery_fee=0,
            total=subtotal,
            notes=(
                f'Pagamento simulado em modo de teste: {method}.'
                if is_test_payment
                else checkout_data.get('notes', '')
            ),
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
        payment = Payment.objects.create(
            order=order,
            reference=f"{reference_prefix}{uuid4().hex[:18].upper()}",
            method=method,
            provider=provider,
            amount=order.total,
            status=payment_status,
            paid_at=paid_at,
        )

        if not is_test_payment and method not in MANUAL_PAYMENT_METHODS:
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
        if method in TEST_PAYMENT_METHODS and not settings.PAYMENTS_TEST_MODE:
            return Response(
                {'detail': 'Este método só está disponível em modo de teste.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if method not in MANUAL_PAYMENT_METHODS + TEST_PAYMENT_METHODS and method not in PAYSUITE_METHODS:
            raise ValidationError({'method': 'Escolhe M-Pesa, e-Mola, cartão, transferência bancária ou dinheiro físico.'})

        customer = get_customer(request.user)
        try:
            with transaction.atomic():
                order, payment = self.create_order(customer, checkout.validated_data)
        except PaySuiteError as error:
            return Response({'detail': str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        order = Order.objects.select_related('customer__user').prefetch_related('items', 'payments').get(pk=order.pk)
        response_data = OrderSerializer(order).data
        response_data['checkout_url'] = payment.checkout_url
        response_data['requires_admin_approval'] = payment.method in MANUAL_PAYMENT_METHODS
        return Response(response_data, status=status.HTTP_201_CREATED)


class PaySuiteWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        signature = request.headers.get('X-Signature', '')
        if not is_valid_webhook_signature(request.body, signature):
            return Response({'detail': 'Assinatura inválida.'}, status=status.HTTP_401_UNAUTHORIZED)

        try:
            payload = json.loads(request.body.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return Response({'detail': 'Payload inválido.'}, status=status.HTTP_400_BAD_REQUEST)

        event = payload.get('event')
        data = payload.get('data') or {}
        provider_payment_id = str(data.get('id') or '').strip()
        reference = str(data.get('reference') or '').strip()
        payment = None
        if provider_payment_id:
            payment = Payment.objects.select_related('order').filter(
                provider='paysuite',
                provider_payment_id=provider_payment_id,
            ).first()
        if payment is None and reference:
            payment = Payment.objects.select_related('order').filter(provider='paysuite', reference=reference).first()
        if payment is None:
            return Response({'status': 'ignored'})

        if event == 'payment.success':
            payment.status = Payment.Status.CONFIRMED
            payment.paid_at = timezone.now()
            payment.failure_reason = ''
            payment.save(update_fields=('status', 'paid_at', 'failure_reason', 'updated_at'))
            if payment.order.status == Order.Status.PENDING:
                payment.order.status = Order.Status.PROCESSING
                payment.order.save(update_fields=('status', 'updated_at'))
        elif event == 'payment.failed':
            payment.status = Payment.Status.FAILED
            payment.paid_at = None
            payment.failure_reason = str(
                data.get('message') or data.get('reason') or data.get('error') or 'Pagamento rejeitado pelo PaySuite.'
            )[:5000]
            payment.save(update_fields=('status', 'paid_at', 'failure_reason', 'updated_at'))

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
