from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('store', '0007_payment_failure_reason'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='method',
            field=models.CharField(
                choices=[
                    ('mpesa', 'M-Pesa'),
                    ('emola', 'e-Mola'),
                    ('credit_card', 'Cartão bancário'),
                    ('visa', 'Cartão Visa'),
                    ('mbway', 'MB WAY'),
                    ('paypal', 'PayPal'),
                    ('apple_pay', 'Apple Pay'),
                    ('bank_card', 'Cartão bancário'),
                    ('bank_transfer', 'Transferência bancária'),
                    ('mobile_wallet', 'Carteira móvel'),
                    ('phone_transfer', 'Transferência por telefone'),
                    ('cash', 'Dinheiro'),
                ],
                max_length=20,
            ),
        ),
    ]
