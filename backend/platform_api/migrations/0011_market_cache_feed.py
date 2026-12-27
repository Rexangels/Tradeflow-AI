from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("platform_api", "0010_order_intent")]
    operations = [
        migrations.AddField("marketdatacache", "feed_key", models.CharField(max_length=255, default="legacy")),
        migrations.AlterUniqueTogether("marketdatacache", {("symbol", "timeframe", "limit", "feed_key")}),
    ]
