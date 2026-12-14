from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('orders', '0025_scheduled_promotions')]

    operations = [
        migrations.AddField(
            model_name='order',
            name='allergy_note',
            field=models.CharField(blank=True, default='', editable=False, max_length=200),
        ),
    ]
