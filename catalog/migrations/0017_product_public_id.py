from django.db import migrations
from config.migration_public_ids import public_ids


class Migration(migrations.Migration):
    dependencies = [('catalog', '0016_quantity_and_order_discounts')]
    operations = public_ids('catalog', 'product')
