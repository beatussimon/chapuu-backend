import uuid

from django.db import migrations, models


def populate(apps, schema_editor):
    products = apps.get_model('catalog', 'Product').objects.using(schema_editor.connection.alias)
    while True:
        batch = list(products.filter(public_id=None).only('pk').order_by('pk')[:500])
        if not batch:
            break
        for product in batch:
            product.public_id = uuid.uuid4()
        products.bulk_update(batch, ['public_id'])


class Migration(migrations.Migration):
    dependencies = [('catalog', '0016_quantity_and_order_discounts')]
    operations = [
        migrations.AddField('product', 'public_id', models.UUIDField(null=True, editable=False)),
        migrations.RunPython(populate, migrations.RunPython.noop),
        migrations.AlterField('product', 'public_id',
                              models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
    ]
