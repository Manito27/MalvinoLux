from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('store', '0006_payment_methods'),
    ]

    operations = [
        migrations.AddField(
            model_name='payment',
            name='failure_reason',
            field=models.TextField(blank=True),
        ),
    ]
