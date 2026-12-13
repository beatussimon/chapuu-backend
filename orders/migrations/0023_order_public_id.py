from django.db import migrations
from config.migration_public_ids import public_ids


class Migration(migrations.Migration):
    dependencies = [('orders', '0022_quantity_and_order_discounts')]
    operations = public_ids('orders', 'order')
