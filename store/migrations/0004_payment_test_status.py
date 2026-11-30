from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('store', '0003_payment_phone_transfer'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='status',
            field=models.CharField(
                choices=[
                    ('pending', 'Pendente'),
                    ('confirmed', 'Confirmado'),
                    ('test_paid', 'Pago de teste'),
                    ('failed', 'Falhado'),
                    ('refunded', 'Reembolsado'),
                ],
                default='pending',
                max_length=12,
            ),
        ),
    ]
