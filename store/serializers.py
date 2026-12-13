from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers

from . import stripe_checkout
from .models import (
    CURRENCY_CODE,
    Cart,
    CartItem,
    Category,
    Customer,
    Order,
    OrderItem,
    Payment,
    Product,
)


User = get_user_model()


def get_user_role(user):
    if user.is_staff:
        return 'admin'
    if Customer.objects.filter(user=user).exists():
        return 'customer'
    return None


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ('id', 'name', 'slug', 'description', 'is_active')
        read_only_fields = ('id', 'slug')


class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True)
    status_label = serializers.CharField(read_only=True)
    expected_stock = serializers.IntegerField(min_value=0, required=False, write_only=True)

    class Meta:
        model = Product
        fields = (
            'id',
            'name',
            'slug',
            'category',
            'category_name',
            'description',
            'price',
            'price_currency',
            'image',
            'image_url',
            'alt',
            'label',
            'tone',
            'stock',
            'expected_stock',
            'is_active',
            'status_label',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'slug', 'created_at', 'updated_at')

    def validate_image(self, image):
        if image and image.size > 5 * 1024 * 1024:
            raise serializers.ValidationError('A imagem não pode ultrapassar 5 MB.')
        return image

    def validate_expected_stock(self, value):
        if self.instance is None:
            raise serializers.ValidationError('O stock anterior aplica-se apenas a artigos existentes.')
        return value


class CustomerSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source='user.email', read_only=True)

    class Meta:
        model = Customer
        fields = ('id', 'name', 'contact', 'email', 'created_at')
        read_only_fields = fields


class CustomerRegistrationSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    contact = serializers.CharField(max_length=40)
    email = serializers.EmailField(max_length=150)
    password = serializers.CharField(write_only=True, min_length=8, trim_whitespace=False)

    def validate_email(self, value):
        email = value.strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError('Já existe uma conta com este email.')
        return email

    def validate_password(self, value):
        try:
            validate_password(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        return value

    def create(self, validated_data):
        email = validated_data['email']
        name_parts = validated_data['name'].strip().split(maxsplit=1)
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=email,
                    email=email,
                    password=validated_data['password'],
                    first_name=name_parts[0],
                    last_name=name_parts[1] if len(name_parts) > 1 else '',
                )
                return Customer.objects.create(user=user, name=validated_data['name'], contact=validated_data['contact'])
        except IntegrityError as error:
            if User.objects.filter(username=email).exists():
                raise serializers.ValidationError({'email': 'Já existe uma conta com este email.'}) from error
            raise


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    access_type = serializers.ChoiceField(
        choices=('admin', 'customer'),
        required=False,
        allow_null=True,
        write_only=True,
    )

    def validate(self, attrs):
        email = attrs['email'].strip()
        password = attrs['password']
        user = User.objects.filter(email__iexact=email).first()

        if user is None or not user.check_password(password) or not user.is_active:
            raise serializers.ValidationError({'detail': 'Email ou palavra-passe inválidos.'})

        role = get_user_role(user)
        requested_role = attrs.get('access_type')
        if role is None:
            raise serializers.ValidationError({'detail': 'Esta conta nao tem um perfil de acesso valido.'})
        if requested_role and requested_role != role:
            role_label = 'administrador' if requested_role == 'admin' else 'cliente'
            raise serializers.ValidationError({'detail': f'Estas credenciais nao pertencem a um {role_label}.'})

        attrs['user'] = user
        return attrs


class CartItemSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    product_id = serializers.PrimaryKeyRelatedField(
        source='product',
        queryset=Product.objects.filter(is_active=True, category__is_active=True),
        write_only=True,
        required=True,
    )
    line_total = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = CartItem
        fields = ('id', 'product', 'product_id', 'quantity', 'line_total')
        read_only_fields = ('id', 'line_total')

    def validate(self, attrs):
        product = attrs.get('product', getattr(self.instance, 'product', None))
        quantity = attrs.get('quantity', getattr(self.instance, 'quantity', 1))
        cart = self.context.get('cart')

        if product is None:
            return attrs
        if self.instance and product.pk != self.instance.product_id:
            raise serializers.ValidationError({'product_id': 'Remove esta linha antes de escolher outro artigo.'})

        existing_quantity = 0
        if cart and self.instance is None:
            existing = CartItem.objects.filter(cart=cart, product=product).first()
            if existing:
                existing_quantity = existing.quantity

        if not product.is_active or not product.category.is_active:
            raise serializers.ValidationError({'product_id': 'Este artigo já não está disponível.'})
        if product.stock < existing_quantity + quantity:
            raise serializers.ValidationError({'quantity': 'A quantidade pedida excede o stock disponível.'})
        return attrs


class CartSerializer(serializers.ModelSerializer):
    items = CartItemSerializer(many=True, read_only=True)
    item_count = serializers.IntegerField(read_only=True)
    subtotal = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    currency = serializers.SerializerMethodField()
    stripe_checkout = serializers.SerializerMethodField()

    class Meta:
        model = Cart
        fields = ('id', 'status', 'items', 'item_count', 'subtotal', 'currency', 'stripe_checkout', 'updated_at')
        read_only_fields = fields

    def get_currency(self, obj):
        return CURRENCY_CODE

    def get_stripe_checkout(self, obj):
        payment = stripe_checkout.pending_payment(obj)
        if payment is None:
            return None
        return {
            'order_id': payment.order_id,
            'order_number': payment.order.order_number,
            'checkout_url': payment.checkout_url,
            'amount': f'{payment.amount:.2f}',
            'currency': payment.currency,
        }


class OrderItemSerializer(serializers.ModelSerializer):
    line_total = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = ('id', 'product', 'product_name', 'quantity', 'unit_price', 'line_total')
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.name', read_only=True)
    customer_email = serializers.EmailField(source='customer.user.email', read_only=True)
    customer_contact = serializers.CharField(source='customer.contact', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)
    payments = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = (
            'id',
            'order_number',
            'customer',
            'customer_name',
            'customer_email',
            'customer_contact',
            'status',
            'status_label',
            'items',
            'payments',
            'subtotal',
            'delivery_fee',
            'total',
            'currency',
            'notes',
            'created_at',
            'updated_at',
        )
        read_only_fields = (
            'id',
            'order_number',
            'customer',
            'customer_name',
            'customer_email',
            'customer_contact',
            'items',
            'payments',
            'subtotal',
            'delivery_fee',
            'total',
            'currency',
            'created_at',
            'updated_at',
        )

    def get_payments(self, obj):
        return [{
            'id': payment.id,
            'reference': payment.reference,
            'method': payment.method,
            'method_label': 'Presencial (dinheiro)' if payment.method == Payment.Method.CASH else payment.get_method_display(),
            'provider': payment.provider,
            'provider_payment_id': payment.provider_payment_id,
            'checkout_url': payment.checkout_url,
            'failure_reason': payment.failure_reason,
            'amount': payment.amount,
            'currency': payment.currency,
            'status': payment.status,
            'status_label': payment.get_status_display(),
            'paid_at': payment.paid_at,
            'invoice_available': payment.status in (Payment.Status.CONFIRMED, Payment.Status.TEST_PAID) and payment.paid_at is not None,
        } for payment in obj.payments.all()]


class OrderCheckoutSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=Payment.Method.choices)
    notes = serializers.CharField(required=False, allow_blank=True)


class PaymentSerializer(serializers.ModelSerializer):
    reference = serializers.CharField(read_only=True)
    order = serializers.PrimaryKeyRelatedField(queryset=Order.objects.all())
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    method_label = serializers.SerializerMethodField()
    order_number = serializers.CharField(source='order.order_number', read_only=True)
    invoice_available = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = (
            'id',
            'reference',
            'order',
            'order_number',
            'method',
            'method_label',
            'provider',
            'provider_payment_id',
            'checkout_url',
            'failure_reason',
            'amount',
            'currency',
            'status',
            'status_label',
            'invoice_available',
            'paid_at',
            'created_at',
            'updated_at',
        )
        read_only_fields = (
            'id',
            'reference',
            'order_number',
            'currency',
            'provider',
            'provider_payment_id',
            'checkout_url',
            'failure_reason',
            'paid_at',
            'created_at',
            'updated_at',
        )

    def validate(self, attrs):
        order = attrs.get('order', getattr(self.instance, 'order', None))
        if self.instance and 'order' in attrs and order.pk != self.instance.order_id:
            raise serializers.ValidationError({'order': 'Nao e possivel transferir um pagamento para outra encomenda.'})
        manual_methods = (Payment.Method.CASH, Payment.Method.BANK_TRANSFER)
        if 'method' in attrs and attrs['method'] not in manual_methods:
            raise serializers.ValidationError({'method': 'Apenas pagamentos em dinheiro ou por transferência bancária podem ser registados manualmente.'})
        if self.instance is None and attrs.get('method') not in manual_methods:
            raise serializers.ValidationError({'method': 'Apenas pagamentos em dinheiro ou por transferência bancária podem ser registados manualmente.'})
        if self.instance is None and order and 'amount' not in attrs:
            attrs['amount'] = order.total
        return attrs

    def get_method_label(self, obj):
        if obj.method == Payment.Method.CASH:
            return 'Presencial (dinheiro)'
        return obj.get_method_display()

    def get_invoice_available(self, obj):
        return obj.status in (Payment.Status.CONFIRMED, Payment.Status.TEST_PAID) and obj.paid_at is not None

    def create(self, validated_data):
        validated_data['reference'] = f"MLP-{uuid4().hex[:12].upper()}"
        validated_data['currency'] = validated_data['order'].currency
        if validated_data.get('status') == Payment.Status.CONFIRMED:
            validated_data.setdefault('paid_at', timezone.now())
        return super().create(validated_data)

    def update(self, instance, validated_data):
        next_status = validated_data.get('status', instance.status)
        if next_status == Payment.Status.CONFIRMED and not instance.paid_at:
            validated_data['paid_at'] = timezone.now()
        elif next_status in (Payment.Status.PENDING, Payment.Status.FAILED) and next_status != instance.status:
            validated_data['paid_at'] = None
        return super().update(instance, validated_data)
