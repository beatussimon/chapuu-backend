from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('users', '0012_business_locations')]

    operations = [
        migrations.CreateModel(
            name='SiteAppearance',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('season', models.CharField(choices=[('auto', 'Automatic'), ('none', 'None'), ('christmas', 'Christmas'), ('new_year', 'New Year'), ('valentine', "Valentine's Day"), ('ramadan', 'Ramadan'), ('eid', 'Eid'), ('easter', 'Easter'), ('spring', 'Spring'), ('summer', 'Summer'), ('autumn', 'Autumn'), ('winter', 'Winter')], default='auto', max_length=16)),
            ],
        ),
    ]
