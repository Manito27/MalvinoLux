import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('store', '0008_payment_test_methods'),
    ]

    operations = [
        migrations.AddField(
            model_name='payment',
            name='checkout_cart',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name='checkout_payments', to='store.cart',
            ),
        ),
        migrations.AddConstraint(
            model_name='payment',
            constraint=models.UniqueConstraint(
                fields=('checkout_cart',),
                condition=models.Q(provider='stripe', status='pending'),
                name='unique_pending_stripe_cart',
            ),
        ),
    ]
