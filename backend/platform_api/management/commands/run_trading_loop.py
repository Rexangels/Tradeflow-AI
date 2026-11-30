"""Always-on trading loop daemon: fast position guardian + close-aligned M15 scanner.

Usage:
    python backend/manage.py run_trading_loop
    python backend/manage.py run_trading_loop --auto-trade --interval-seconds 30
    python backend/manage.py run_trading_loop --once --symbols EUR/USD,BTC/USD

Runs two cadences in one supervised process:
1. Fast Guardian (every `--interval-seconds`, default 30s):
   - Reconciles broker-side MT5 SL/TP closes into TradeLog
   - Promotes +1.0R positions to breakeven and ratchets +1.5R trailing stops
   - Updates `AppSetting(key="trading_loop_heartbeat")` for health monitoring
2. Market Scanner (every `--scan-interval-minutes`, default 15m, aligned to bar close):
   - Invokes `scan_markets` with optional `--auto-trade` and `--symbols`
"""

from __future__ import annotations

import logging
import signal
import time
from datetime import timezone as dt_timezone

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from platform_api.models import AppSetting

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Run the always-on position guardian and close-aligned M15 market scanner."

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._running = True

    def add_arguments(self, parser):
        parser.add_argument("--interval-seconds", type=int, default=30, help="Position guardian cadence in seconds.")
        parser.add_argument("--scan-interval-minutes", type=int, default=15, help="Market scan cadence in minutes.")
        parser.add_argument("--symbols", default="", help="Optional comma-separated symbols to scan.")
        parser.add_argument("--auto-trade", action="store_true", help="Enable autonomous execution on TRADEABLE flips.")
        parser.add_argument("--mode", choices=("swing", "intraday"), default="swing", help="Alignment mode: swing or intraday.")
        parser.add_argument("--once", action="store_true", help="Run a single guardian + scan cycle and exit.")

    def _handle_signal(self, signum, _frame):
        self.stdout.write(f"Received signal {signum}; shutting down trading loop cleanly...")
        self._running = False

    def run_guardian_tick(self) -> dict:
        """Execute one fast guardian pass: reconcile closed trades + manage open stops."""
        from platform_api.services.order_execution import OrderExecutionService
        from platform_api.services.trade_monitor import TradeMonitorService

        sync_report = {"connected": False, "synced": 0}
        try:
            sync_report = OrderExecutionService.sync_closed_mt5_trade_logs()
        except Exception as exc:
            logger.warning("Guardian MT5 sync failed: %s", exc)
            sync_report = {"connected": False, "synced": 0, "error": str(exc)}

        be_report = {"checked": 0, "promoted_to_breakeven": []}
        try:
            be_report = TradeMonitorService.auto_manage_open_positions(breakeven_trigger_r=1.0)
        except Exception as exc:
            logger.warning("Guardian auto_manage_open_positions failed: %s", exc)
            be_report = {"checked": 0, "promoted_to_breakeven": [], "error": str(exc)}

        return {
            "synced_closes": int(sync_report.get("synced", 0)),
            "broker_connected": bool(sync_report.get("connected", False)),
            "positions_checked": int(be_report.get("checked", 0)),
            "promoted_count": len(be_report.get("promoted_to_breakeven", [])),
            "sync_error": sync_report.get("error"),
            "guardian_error": be_report.get("error"),
        }

    def _should_run_scan(self, now_utc, last_scan_bucket: int | None, scan_interval_minutes: int) -> tuple[bool, int]:
        bucket = int(now_utc.timestamp() // max(60, scan_interval_minutes * 60))
        if last_scan_bucket is None:
            return True, bucket
        # Run 1 minute after bar close (e.g. :01, :16, :31, :46) once per bucket
        if bucket != last_scan_bucket and (now_utc.minute % max(1, scan_interval_minutes)) >= 1:
            return True, bucket
        return False, last_scan_bucket

    def handle(self, *args, **options):
        interval_sec = max(5, int(options.get("interval_seconds", 30)))
        scan_interval_min = max(1, int(options.get("scan_interval_minutes", 15)))
        symbols = (options.get("symbols") or "").strip()
        cli_auto_trade = bool(options.get("auto_trade", False))
        cli_mode = str(options.get("mode") or "swing").lower()
        run_once = bool(options.get("once", False))

        # Seed or sync live kill-switch config so the Dashboard UI can toggle auto-trade & mode live
        existing_cfg = AppSetting.objects.filter(key="trading_bot_config").first()
        if not existing_cfg:
            AppSetting.objects.create(
                key="trading_bot_config",
                value={
                    "auto_trade_enabled": cli_auto_trade,
                    "mode": cli_mode,
                    "updated_at": timezone.now().isoformat(),
                },
            )
        elif cli_auto_trade and not (existing_cfg.value or {}).get("auto_trade_enabled"):
            cfg_val = dict(existing_cfg.value or {})
            cfg_val["auto_trade_enabled"] = True
            cfg_val["mode"] = cli_mode
            cfg_val["updated_at"] = timezone.now().isoformat()
            existing_cfg.value = cfg_val
            existing_cfg.save(update_fields=["value", "updated_at"])

        try:
            signal.signal(signal.SIGINT, self._handle_signal)
            signal.signal(signal.SIGTERM, self._handle_signal)
        except ValueError:
            pass  # Signals unavailable outside main thread (e.g. unit tests)

        last_scan_bucket: int | None = None
        last_scan_at: str | None = None

        self.stdout.write(
            self.style.SUCCESS(
                f"TradeFlow loop started (guardian={interval_sec}s, scan={scan_interval_min}m, mode={cli_mode}, auto_trade={cli_auto_trade})."
            )
        )

        while self._running:
            now_utc = timezone.now().astimezone(dt_timezone.utc)
            # Read live kill switch & mode from DB every tick so UI changes apply within 30s
            live_cfg_row = AppSetting.objects.filter(key="trading_bot_config").first()
            live_cfg = live_cfg_row.value if (live_cfg_row and isinstance(live_cfg_row.value, dict)) else {}
            auto_trade = bool(live_cfg.get("auto_trade_enabled", cli_auto_trade))
            active_mode = str(live_cfg.get("mode", cli_mode)).lower()
            if active_mode not in ("swing", "intraday"):
                active_mode = "swing"

            guardian = self.run_guardian_tick()

            do_scan, next_bucket = self._should_run_scan(now_utc, last_scan_bucket, scan_interval_min)
            scan_error = None
            if do_scan or run_once:
                try:
                    cmd_kwargs = {"mode": active_mode}
                    if symbols:
                        cmd_kwargs["symbols"] = symbols
                    if auto_trade:
                        cmd_kwargs["auto_trade"] = True
                    call_command("scan_markets", stdout=self.stdout, **cmd_kwargs)
                    last_scan_bucket = next_bucket
                    last_scan_at = now_utc.isoformat()
                except Exception as exc:
                    scan_error = str(exc)
                    logger.error("Trading loop scan_markets failed: %s", exc, exc_info=True)

            heartbeat = {
                "last_tick_at": now_utc.isoformat(),
                "last_scan_at": last_scan_at,
                "auto_trade": auto_trade,
                "mode": active_mode,
                "guardian": guardian,
                "scan_error": scan_error,
            }
            try:
                AppSetting.objects.update_or_create(
                    key="trading_loop_heartbeat",
                    defaults={"value": heartbeat},
                )
            except Exception as exc:
                logger.warning("Could not persist trading_loop_heartbeat: %s", exc)

            if run_once:
                break

            # Interruptible sleep so SIGINT exits promptly
            for _ in range(interval_sec):
                if not self._running:
                    break
                time.sleep(1)
