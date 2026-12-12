from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('orders', '0019_order_discount_amount_order_pos_custom_items')]

    operations = [
        migrations.AddField(
            model_name='orderitem',
            name='selected_options',
            field=models.JSONField(default=dict, blank=True),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='option_summary',
            field=models.JSONField(default=list, blank=True),
        ),
    ]
