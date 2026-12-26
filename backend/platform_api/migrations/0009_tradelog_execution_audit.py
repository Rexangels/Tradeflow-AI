from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("platform_api", "0008_tradelog_initial_stop_loss"),
    ]

    operations = [
        migrations.AddField(
            model_name="tradelog",
            name="execution_audit",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
