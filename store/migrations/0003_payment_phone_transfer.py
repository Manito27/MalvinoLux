from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('store', '0002_product_image'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='method',
            field=models.CharField(
                choices=[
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
