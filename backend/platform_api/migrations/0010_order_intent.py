from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("platform_api", "0009_tradelog_execution_audit")]
    operations = [
        migrations.AddField("tradelog", "intent_key", models.CharField(max_length=64, unique=True, null=True, blank=True)),
        migrations.AlterField("aisignal", "timeframe", models.CharField(max_length=24)),
    ]
