from django.contrib import admin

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
    list_display = ('reference', 'order', 'method', 'amount', 'currency', 'status', 'paid_at')
    list_filter = ('method', 'status', 'currency', 'created_at')
    search_fields = ('reference', 'order__order_number', 'order__customer__name')
    readonly_fields = ('currency', 'created_at', 'updated_at')
