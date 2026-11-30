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
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet, ReadOnlyModelViewSet

from .models import Cart, CartItem, Category, Customer, Order, OrderItem, Payment, Product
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
        return Response({
            'phone_transfer_number': settings.STORE_PAYMENT_PHONE,
            'test_mode': settings.PAYMENTS_TEST_MODE,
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
    http_method_names = ('get', 'head', 'options')
    search_fields = ('reference', 'order__order_number', 'order__customer__name')
    ordering_fields = ('created_at', 'amount', 'status')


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


class CustomerOrderInvoiceView(APIView):
    permission_classes = [IsAuthenticated]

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
