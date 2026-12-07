from django.contrib import admin
from django.utils import timezone

from .models import Cart, CartItem, Category, Customer, Order, OrderItem, Payment, Product


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'is_active', 'updated_at')
    list_filter = ('is_active',)
    search_fields = ('name',)
    prepopulated_fields = {'slug': ('name',)}


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'category', 'price', 'stock', 'status_label', 'is_active')
    list_filter = ('category', 'label', 'tone', 'is_active')
    search_fields = ('name', 'description', 'category__name')
    prepopulated_fields = {'slug': ('name',)}
    list_editable = ('price', 'stock', 'is_active')


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ('name', 'email', 'contact', 'created_at')
    search_fields = ('name', 'contact', 'user__email')
    readonly_fields = ('created_at', 'updated_at')

    @admin.display(description='Email', ordering='user__email')
    def email(self, obj):
        return obj.user.email


class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0
    autocomplete_fields = ('product',)


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = ('id', 'customer', 'status', 'item_count', 'subtotal', 'updated_at')
    list_filter = ('status',)
    search_fields = ('customer__name', 'customer__user__email', 'session_key')
    inlines = (CartItemInline,)
    readonly_fields = ('created_at', 'updated_at', 'item_count', 'subtotal')


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    autocomplete_fields = ('product',)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ('order_number', 'customer', 'status', 'total', 'currency', 'created_at')
    list_filter = ('status', 'currency', 'created_at')
    search_fields = ('order_number', 'customer__name', 'customer__user__email')
    inlines = (OrderItemInline,)
    readonly_fields = ('currency', 'created_at', 'updated_at')


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ('reference', 'order', 'method', 'provider', 'amount', 'currency', 'status', 'paid_at')
    list_filter = ('method', 'status', 'currency', 'created_at')
    search_fields = ('reference', 'order__order_number', 'order__customer__name')
    readonly_fields = ('currency', 'created_at', 'updated_at')
    actions = ('approve_manual_payments',)

    @admin.action(description='Confirmar recebimentos manuais selecionados')
    def approve_manual_payments(self, request, queryset):
        approved = 0
        for payment in queryset.filter(
            method__in=(Payment.Method.CASH, Payment.Method.BANK_TRANSFER),
            status=Payment.Status.PENDING,
        ):
            payment.status = Payment.Status.CONFIRMED
            payment.paid_at = timezone.now()
            payment.save(update_fields=('status', 'paid_at', 'updated_at'))
            if payment.order.status == Order.Status.PENDING:
                payment.order.status = Order.Status.PROCESSING
                payment.order.save(update_fields=('status', 'updated_at'))
            approved += 1
        self.message_user(request, f'{approved} pagamento(s) manual(is) confirmado(s).')
