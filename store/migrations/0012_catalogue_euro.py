from decimal import Decimal, ROUND_HALF_UP

from django.core.validators import MinValueValidator
from django.db import migrations, models


# Banco de Moçambique, taxa média de referência às 15h30 de 11/12/2026.
METICAIS_PER_EURO = Decimal('69.16')


def convert_catalogue_prices(apps, schema_editor):
    product = apps.get_model('store', 'Product')
    db_alias = schema_editor.connection.alias
    articles = product.objects.using(db_alias).filter(price_currency='MZN').only('price')
    for article in articles.iterator():
        article.price = (article.price / METICAIS_PER_EURO).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        article.price_currency = 'EUR'
        article.save(using=db_alias, update_fields=('price', 'price_currency'))


class Migration(migrations.Migration):
    dependencies = [('store', '0011_stripe_international_checkout')]

    operations = [
        migrations.AddField(
            model_name='product',
            name='price_currency',
            field=models.CharField(max_length=3, default='MZN', editable=False),
        ),
        migrations.RunPython(convert_catalogue_prices),
        migrations.AlterField(
            model_name='product',
            name='price_currency',
            field=models.CharField(max_length=3, default='EUR', editable=False),
        ),
        migrations.AlterField(
            model_name='product',
            name='price',
            field=models.DecimalField(
                max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.00'))],
                help_text='Preço em euros (EUR).',
            ),
        ),
        migrations.AlterField(
            model_name='order',
            name='currency',
            field=models.CharField(max_length=3, default='EUR', editable=False),
        ),
        migrations.AlterField(
            model_name='payment',
            name='currency',
            field=models.CharField(max_length=3, default='EUR', editable=False),
        ),
    ]
