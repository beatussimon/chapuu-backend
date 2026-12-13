"""Frozen migration helpers. Keep independent of application models."""
import uuid

from django.db import migrations, models


def backfill(apps, schema_editor, app_label, name):
    rows = apps.get_model(app_label, name).objects.using(schema_editor.connection.alias)
    after = None
    while True:
        query = rows.filter(public_id__isnull=True).order_by('pk')
        if after is not None:
            query = query.filter(pk__gt=after)
        batch = list(query.only('pk')[:500])
        if not batch:
            break
        for record in batch:
            record.public_id = uuid.uuid4()
        rows.bulk_update(batch, ['public_id'])
        after = batch[-1].pk


def keep_older_writers_compatible(apps, schema_editor, app_label, name):
    # The previous application can still insert rows during the activation
    # window or after an image rollback. PostgreSQL 16 supplies this function.
    if schema_editor.connection.vendor == 'postgresql':
        table = schema_editor.quote_name(apps.get_model(app_label, name)._meta.db_table)
        schema_editor.execute(f'ALTER TABLE {table} ALTER COLUMN public_id SET DEFAULT gen_random_uuid()')


def public_ids(app_label, *names):
    from functools import partial
    operations = []
    for name in names:
        populate = partial(backfill, app_label=app_label, name=name)
        operations.extend([
            migrations.AddField(name, 'public_id', models.UUIDField(null=True, editable=False)),
            migrations.RunPython(populate, migrations.RunPython.noop),
            migrations.AlterField(name, 'public_id', models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
            migrations.RunPython(partial(keep_older_writers_compatible, app_label=app_label, name=name),
                                 migrations.RunPython.noop),
        ])
    return operations
