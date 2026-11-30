from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('store', '0004_payment_test_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='payment',
            name='checkout_url',
            field=models.URLField(blank=True, max_length=1000),
        ),
        migrations.AddField(
            model_name='payment',
            name='provider',
            field=models.CharField(default='manual', max_length=20),
        ),
        migrations.AddField(
            model_name='payment',
            name='provider_payment_id',
            field=models.CharField(blank=True, max_length=100),
        ),
    ]
