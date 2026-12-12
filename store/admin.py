from django.contrib import admin
from rest_framework.exceptions import ValidationError

from .fulfillment import MANUAL_PAYMENT_METHODS, approve_manual_payment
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

    def save_model(self, request, obj, form, change):
        if not change:
            super().save_model(request, obj, form, change)
        elif form.changed_data:
            obj.save(update_fields=(*form.changed_data, 'updated_at'))

    def get_deleted_objects(self, objs, request):
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        if OrderItem.objects.filter(product__in=objs, order__stock_state=Order.StockState.RESERVED).exists():
            protected.append('Há artigos com stock reservado em encomendas pendentes.')
        return deleted, counts, permissions, protected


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

    def has_add_permission(self, request, obj=None):
        return not (obj and obj.payments.exists()) and super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return not (obj and obj.payments.exists()) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and obj.payments.exists()) and super().has_delete_permission(request, obj)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ('order_number', 'customer', 'status', 'total', 'currency', 'created_at')
    list_filter = ('status', 'currency', 'created_at')
    search_fields = ('order_number', 'customer__name', 'customer__user__email')
    inlines = (OrderItemInline,)
    readonly_fields = ('currency', 'stock_state', 'created_at', 'updated_at')

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj and obj.payments.exists():
            return (*fields, 'status', 'customer', 'order_number', 'subtotal', 'delivery_fee', 'total')
        return fields


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ('reference', 'order', 'method', 'provider', 'amount', 'currency', 'status', 'paid_at')
    list_filter = ('method', 'status', 'currency', 'created_at')
    search_fields = ('reference', 'order__order_number', 'order__customer__name')
    readonly_fields = ('checkout_cart', 'currency', 'created_at', 'updated_at')
    actions = ('approve_manual_payments',)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description='Confirmar recebimentos manuais selecionados')
    def approve_manual_payments(self, request, queryset):
        approved = 0
        for payment in queryset.filter(
            method__in=MANUAL_PAYMENT_METHODS, provider='manual',
            status=Payment.Status.PENDING, order__status=Order.Status.PENDING,
        ):
            try:
                approve_manual_payment(payment)
            except ValidationError:
                continue
            approved += 1
        self.message_user(request, f'{approved} pagamento(s) manual(is) confirmado(s).')
