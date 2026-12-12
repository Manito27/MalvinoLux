from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('store', '0009_stripe_checkout_cart')]

    operations = [
        migrations.AddField(
            model_name='order',
            name='stock_state',
            field=models.CharField(
                choices=[
                    ('untracked', 'Sem movimento de stock'),
                    ('reserved', 'Reservado'),
                    ('sold', 'Vendido'),
                    ('released', 'Devolvido ao stock'),
                ],
                db_default='untracked',
                default='untracked',
                max_length=10,
            ),
        ),
    ]
