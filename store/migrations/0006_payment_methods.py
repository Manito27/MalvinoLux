from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('store', '0005_payment_provider_fields'),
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
