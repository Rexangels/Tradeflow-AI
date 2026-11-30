from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("platform_api", "0007_market_data_snapshots"),
    ]

    operations = [
        migrations.AddField(
            model_name="tradelog",
            name="initial_stop_loss",
            field=models.FloatField(blank=True, null=True),
        ),
    ]
