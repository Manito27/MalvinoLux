from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.text import slugify


CURRENCY_CODE = 'EUR'


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Category(TimestampedModel):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True, blank=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'categoria'
        verbose_name_plural = 'categorias'

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Customer(TimestampedModel):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='store_customer',
    )
    name = models.CharField(max_length=150)
    contact = models.CharField(max_length=40)

    class Meta:
        ordering = ['name']
        verbose_name = 'cliente'
        verbose_name_plural = 'clientes'

    @property
    def email(self):
        return self.user.email

    def __str__(self):
        return self.name


class Product(TimestampedModel):
    class Badge(models.TextChoices):
        BEST_SELLER = 'best_seller', 'Mais vendido'
        NEW = 'new', 'Novo'

    class ColorTone(models.TextChoices):
        STONE = 'stone', 'Pedra'
        NAVY = 'navy', 'Azul-marinho'
        BROWN = 'brown', 'Castanho'
        WHITE = 'white', 'Branco'

    name = models.CharField(max_length=180)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name='products',
    )
    description = models.TextField(blank=True)
    price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text='Preço em euros (EUR).',
    )
    price_currency = models.CharField(max_length=3, default=CURRENCY_CODE, editable=False)
    image = models.ImageField(upload_to='products/%Y/%m/', blank=True, null=True)
    image_url = models.URLField(max_length=1000, blank=True)
    alt = models.CharField(max_length=240, blank=True)
    label = models.CharField(max_length=20, choices=Badge.choices, blank=True)
    tone = models.CharField(max_length=20, choices=ColorTone.choices, blank=True)
    stock = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'artigo'
        verbose_name_plural = 'artigos'
        indexes = [
            models.Index(fields=['is_active', 'category']),
            models.Index(fields=['name']),
        ]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    @property
    def status_label(self):
        if self.stock == 0:
            return 'Sem stock'
        return 'Publicado' if self.is_active else 'Rascunho'

    @property
    def is_in_stock(self):
        return self.stock > 0

    def __str__(self):
        return self.name


class Cart(TimestampedModel):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Ativo'
        CONVERTED = 'converted', 'Convertido em encomenda'
        ABANDONED = 'abandoned', 'Abandonado'

    customer = models.ForeignKey(
        Customer,
        on_delete=models.SET_NULL,
        related_name='carts',
        null=True,
        blank=True,
    )
    session_key = models.CharField(max_length=64, blank=True, db_index=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'saco de compras'
        verbose_name_plural = 'sacos de compras'

    @property
    def item_count(self):
        return sum(item.quantity for item in self.items.all())

    @property
    def subtotal(self):
        return sum(
            (item.product.price * item.quantity for item in self.items.select_related('product')),
            Decimal('0.00'),
        )

    def __str__(self):
        return f'Saco #{self.pk or "novo"}'


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='cart_items')
    quantity = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = 'artigo no saco'
        verbose_name_plural = 'artigos no saco'
        constraints = [
            models.UniqueConstraint(fields=['cart', 'product'], name='unique_product_per_cart'),
        ]

    @property
    def line_total(self):
        return self.product.price * self.quantity

    def __str__(self):
        return f'{self.quantity} × {self.product.name}'


class Order(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pendente'
        PROCESSING = 'processing', 'A processar'
        SHIPPED = 'shipped', 'Enviada'
        DELIVERED = 'delivered', 'Entregue'
        CANCELLED = 'cancelled', 'Cancelada'

    class StockState(models.TextChoices):
        UNTRACKED = 'untracked', 'Sem movimento de stock'
        RESERVED = 'reserved', 'Reservado'
        SOLD = 'sold', 'Vendido'
        RELEASED = 'released', 'Devolvido ao stock'

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='orders')
    order_number = models.CharField(max_length=24, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    stock_state = models.CharField(
        max_length=10, choices=StockState.choices, default=StockState.UNTRACKED, db_default=StockState.UNTRACKED,
    )
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    delivery_fee = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    currency = models.CharField(max_length=3, default=CURRENCY_CODE, editable=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'encomenda'
        verbose_name_plural = 'encomendas'
        indexes = [
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self):
        return self.order_number


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        related_name='order_items',
        null=True,
        blank=True,
    )
    product_name = models.CharField(max_length=180)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ['pk']
        verbose_name = 'artigo encomendado'
        verbose_name_plural = 'artigos encomendados'

    @property
    def line_total(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return f'{self.quantity} × {self.product_name}'


class Payment(TimestampedModel):
    class Method(models.TextChoices):
        MPESA = 'mpesa', 'M-Pesa'
        EMOLA = 'emola', 'e-Mola'
        CREDIT_CARD = 'credit_card', 'Cartão bancário'
        VISA = 'visa', 'Cartão Visa'
        STRIPE = 'stripe', 'Pagamento internacional Stripe'
        MBWAY = 'mbway', 'MB WAY'
        PAYPAL = 'paypal', 'PayPal'
        APPLE_PAY = 'apple_pay', 'Apple Pay'
        BANK_CARD = 'bank_card', 'Cartão bancário'
        BANK_TRANSFER = 'bank_transfer', 'Transferência bancária'
        MOBILE_WALLET = 'mobile_wallet', 'Carteira móvel'
        PHONE_TRANSFER = 'phone_transfer', 'Transferência por telefone'
        CASH = 'cash', 'Dinheiro'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pendente'
        CONFIRMED = 'confirmed', 'Confirmado'
        TEST_PAID = 'test_paid', 'Pago de teste'
        FAILED = 'failed', 'Falhado'
        REFUNDED = 'refunded', 'Reembolsado'

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name='payments')
    checkout_cart = models.ForeignKey(
        Cart, on_delete=models.PROTECT, related_name='checkout_payments', null=True, blank=True,
    )
    reference = models.CharField(max_length=64, unique=True)
    method = models.CharField(max_length=20, choices=Method.choices)
    provider = models.CharField(max_length=20, default='manual')
    provider_payment_id = models.CharField(max_length=100, blank=True)
    checkout_url = models.URLField(max_length=1000, blank=True)
    checkout_amount_minor = models.PositiveBigIntegerField(null=True, blank=True, editable=False)
    checkout_currency = models.CharField(max_length=3, blank=True, editable=False)
    failure_reason = models.TextField(blank=True)
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    currency = models.CharField(max_length=3, default=CURRENCY_CODE, editable=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'pagamento'
        verbose_name_plural = 'pagamentos'
        indexes = [
            models.Index(fields=['status', 'created_at']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['checkout_cart'],
                condition=models.Q(provider='stripe', status='pending'),
                name='unique_pending_stripe_cart',
            ),
        ]

    def __str__(self):
        return self.reference
