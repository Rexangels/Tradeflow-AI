"""Persist a complete, explicitly sourced OHLCV interval for reproducible research."""
from datetime import datetime

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from platform_api.services.market_data import SUPPORTED_TIMEFRAMES
from platform_api.services.market_data_snapshots import capture_range


class Command(BaseCommand):
    help = "Capture [start, end) with timezone-aware ISO dates and no provider fallback."

    def add_arguments(self, parser):
        parser.add_argument("--owner-id", required=True)
        parser.add_argument("--symbol", required=True)
        parser.add_argument("--timeframe", choices=sorted(SUPPORTED_TIMEFRAMES), required=True)
        parser.add_argument("--provider", choices=["mt5", "alpaca"], required=True)
        parser.add_argument("--start", type=datetime.fromisoformat, required=True)
        parser.add_argument("--end", type=datetime.fromisoformat, required=True)

    def handle(self, **opts):
        owner = get_user_model().objects.filter(pk=opts["owner_id"]).first()
        if owner is None:
            raise CommandError("Owner not found")
        try:
            snapshot = capture_range(owner, opts["symbol"], opts["timeframe"], opts["provider"],
                                     opts["start"], opts["end"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"{snapshot.pk} {snapshot.candle_count} bars {snapshot.content_sha256}")
