"""In-process background autonomous trading bot manager.

Allows starting and stopping the 30s position guardian + M15 close-aligned
market scanner directly from the Dashboard UI (1-click Start/Stop) without
needing a separate terminal window. Still shares AppSetting state with the
standalone `run_trading_loop` CLI command.
"""

from __future__ import annotations

import io
import logging
import threading
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any, Optional

from django.core.management import call_command
from django.db import close_old_connections
from django.utils import timezone

from platform_api.models import AppSetting

logger = logging.getLogger(__name__)


class TradingBotManager:
    _lock = threading.Lock()
    _thread: Optional[threading.Thread] = None
    _stop_event = threading.Event()
    _interval_seconds: int = 30
    _scan_interval_minutes: int = 15
    _is_scanning: bool = False
    _force_scan_event = threading.Event()

    @classmethod
    def is_thread_running(cls) -> bool:
        return bool(cls._thread is not None and cls._thread.is_alive() and not cls._stop_event.is_set())

    @classmethod
    def get_config(cls) -> dict[str, Any]:
        row = AppSetting.objects.filter(key="trading_bot_config").first()
        cfg = dict(row.value) if (row and isinstance(row.value, dict)) else {}
        mode = str(cfg.get("mode", "swing")).lower()
        if mode not in ("swing", "intraday"):
            mode = "swing"
        return {
            "auto_trade_enabled": bool(cfg.get("auto_trade_enabled", False)),
            "mode": mode,
            "updated_at": cfg.get("updated_at"),
        }

    @classmethod
    def update_config(
        cls,
        *,
        auto_trade_enabled: Optional[bool] = None,
        mode: Optional[str] = None,
    ) -> dict[str, Any]:
        cfg = cls.get_config()
        if auto_trade_enabled is not None:
            cfg["auto_trade_enabled"] = bool(auto_trade_enabled)
        if mode is not None:
            clean_mode = str(mode).lower().strip()
            if clean_mode in ("swing", "intraday"):
                cfg["mode"] = clean_mode
        cfg["updated_at"] = timezone.now().isoformat()
        AppSetting.objects.update_or_create(key="trading_bot_config", defaults={"value": cfg})
        return cfg

    @classmethod
    def start(
        cls,
        *,
        auto_trade: Optional[bool] = None,
        mode: Optional[str] = None,
        interval_seconds: int = 30,
        scan_interval_minutes: int = 15,
    ) -> dict[str, Any]:
        with cls._lock:
            cfg = cls.update_config(
                auto_trade_enabled=True if auto_trade is None else auto_trade,
                mode=mode,
            )
            cls._interval_seconds = max(5, int(interval_seconds))
            cls._scan_interval_minutes = max(1, int(scan_interval_minutes))

            if cls._thread is not None and cls._thread.is_alive():
                cls._stop_event.clear()
                return cls.get_status()

            cls._stop_event = threading.Event()
            # Write immediate heartbeat so UI flips to Alive instantly before first scan finishes
            now_iso = timezone.now().astimezone(dt_timezone.utc).isoformat()
            AppSetting.objects.update_or_create(
                key="trading_loop_heartbeat",
                defaults={
                    "value": {
                        "state": "running",
                        "source": "in_process_bot",
                        "last_tick_at": now_iso,
                        "last_scan_at": None,
                        "auto_trade": cfg["auto_trade_enabled"],
                        "mode": cfg["mode"],
                        "guardian": {"positions_checked": 0, "promoted_count": 0, "synced_closes": 0},
                        "scan_error": None,
                        "last_scan_output": "Starting initial market scan...",
                    }
                },
            )

            cls._thread = threading.Thread(
                target=cls._loop,
                name="tradeflow-auto-bot",
                daemon=True,
            )
            cls._thread.start()
            return cls.get_status()

    @classmethod
    def trigger_scan_now(cls) -> dict[str, Any]:
        """Triggers an immediate scan either via the running bot thread or synchronously."""
        if cls.is_thread_running():
            cls._force_scan_event.set()
            return cls.get_status()

        cfg = cls.get_config()
        cls._is_scanning = True
        try:
            buf = io.StringIO()
            cmd_kwargs: dict[str, Any] = {"mode": cfg["mode"]}
            if cfg["auto_trade_enabled"]:
                cmd_kwargs["auto_trade"] = True
            call_command("scan_markets", stdout=buf, **cmd_kwargs)
            lines = [line.strip() for line in buf.getvalue().splitlines() if line.strip()]
            hb_row = AppSetting.objects.filter(key="trading_loop_heartbeat").first()
            hb = dict(hb_row.value) if (hb_row and isinstance(hb_row.value, dict)) else {}
            hb["last_scan_at"] = timezone.now().astimezone(dt_timezone.utc).isoformat()
            hb["last_scan_output"] = lines[-1] if lines else "Scan completed."
            hb["scan_error"] = None
            AppSetting.objects.update_or_create(key="trading_loop_heartbeat", defaults={"value": hb})
        finally:
            cls._is_scanning = False
        return cls.get_status()

    @classmethod
    def _compute_next_scan_iso(cls, now_utc: datetime) -> str:
        interval = max(1, int(cls._scan_interval_minutes))
        # Scans run at minute % interval == 1 (e.g. :01, :16, :31, :46)
        current_bucket_start = now_utc.replace(second=0, microsecond=0)
        rem = current_bucket_start.minute % interval
        if rem == 0:
            next_dt = current_bucket_start + timedelta(minutes=1)
        else:
            next_dt = current_bucket_start + timedelta(minutes=(interval - rem + 1))
        return next_dt.isoformat()
    @classmethod
    def stop(cls) -> dict[str, Any]:
        with cls._lock:
            cls._stop_event.set()
            cls._force_scan_event.set()
            thread = cls._thread
            cls._thread = None

        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

        hb_row = AppSetting.objects.filter(key="trading_loop_heartbeat").first()
        hb = dict(hb_row.value) if (hb_row and isinstance(hb_row.value, dict)) else {}
        hb["state"] = "stopped"
        hb["stopped_at"] = timezone.now().astimezone(dt_timezone.utc).isoformat()
        AppSetting.objects.update_or_create(key="trading_loop_heartbeat", defaults={"value": hb})
        return cls.get_status()

    @classmethod
    def _loop(cls) -> None:
        from platform_api.services.order_execution import OrderExecutionService
        from platform_api.services.trade_monitor import TradeMonitorService

        last_scan_bucket: Optional[int] = None
        last_scan_at: Optional[str] = None
        last_scan_output: str = ""
        cached_cfg: dict[str, Any] = {"auto_trade_enabled": True, "mode": "swing"}

        while not cls._stop_event.is_set():
            try:
                close_old_connections()
                now_utc = timezone.now().astimezone(dt_timezone.utc)
                try:
                    cfg = cls.get_config()
                    cached_cfg = cfg
                except Exception as cfg_exc:
                    logger.warning("In-process bot config read skipped (transient DB lock): %s", cfg_exc)
                    cfg = cached_cfg
                auto_trade = cfg["auto_trade_enabled"]
                active_mode = cfg["mode"]

                # 1. Fast position guardian (reconcile broker closes + +1R BE / +1.5R trail)
                sync_report: dict[str, Any] = {"connected": False, "synced": 0}
                try:
                    sync_report = OrderExecutionService.sync_closed_mt5_trade_logs()
                except Exception as exc:
                    logger.warning("In-process bot MT5 sync error: %s", exc)
                    sync_report = {"connected": False, "synced": 0, "error": str(exc)}

                be_report: dict[str, Any] = {"checked": 0, "promoted_to_breakeven": []}
                try:
                    be_report = TradeMonitorService.auto_manage_open_positions()
                except Exception as exc:
                    logger.warning("In-process bot guardian error: %s", exc)
                    be_report = {"checked": 0, "promoted_to_breakeven": [], "error": str(exc)}

                guardian = {
                    "synced_closes": int(sync_report.get("synced", 0)),
                    "broker_connected": bool(sync_report.get("connected", False)),
                    "positions_checked": int(be_report.get("checked", 0)),
                    "promoted_count": len(be_report.get("promoted_to_breakeven", [])),
                    "sync_error": sync_report.get("error"),
                    "guardian_error": be_report.get("error"),
                }

                # 2. Run market scan immediately on first tick, on manual trigger, or on each bar close (:01, :16, :31, :46)
                bucket = int(now_utc.timestamp() // max(60, cls._scan_interval_minutes * 60))
                manual_scan = cls._force_scan_event.is_set()
                if manual_scan:
                    cls._force_scan_event.clear()
                should_scan = manual_scan or last_scan_bucket is None or (
                    bucket != last_scan_bucket and (now_utc.minute % max(1, cls._scan_interval_minutes)) >= 1
                )
                scan_error: Optional[str] = None
                if should_scan and not cls._stop_event.is_set():
                    buf = io.StringIO()
                    cls._is_scanning = True
                    try:
                        cmd_kwargs: dict[str, Any] = {"mode": active_mode}
                        if auto_trade:
                            cmd_kwargs["auto_trade"] = True
                        call_command("scan_markets", stdout=buf, **cmd_kwargs)
                        last_scan_bucket = bucket
                        last_scan_at = now_utc.isoformat()
                        lines = [line.strip() for line in buf.getvalue().splitlines() if line.strip()]
                        last_scan_output = lines[-1] if lines else "Scan completed."
                    except Exception as exc:
                        scan_error = str(exc)
                        logger.error("In-process bot scan_markets failed: %s", exc, exc_info=True)
                    finally:
                        cls._is_scanning = False

                if not cls._stop_event.is_set():
                    try:
                        AppSetting.objects.update_or_create(
                            key="trading_loop_heartbeat",
                            defaults={
                                "value": {
                                    "state": "running",
                                    "source": "in_process_bot",
                                    "last_tick_at": now_utc.isoformat(),
                                    "last_scan_at": last_scan_at,
                                    "auto_trade": auto_trade,
                                    "mode": active_mode,
                                    "guardian": guardian,
                                    "scan_error": scan_error,
                                    "last_scan_output": last_scan_output,
                                }
                            },
                        )
                    except Exception as exc:
                        logger.warning("In-process bot could not save heartbeat: %s", exc)
            except Exception as loop_exc:
                logger.error("In-process bot tick recovered from unexpected error: %s", loop_exc, exc_info=True)
            finally:
                close_old_connections()

            # Wake early if either stop or manual scan_now is requested
            for _ in range(cls._interval_seconds):
                if cls._stop_event.is_set() or cls._force_scan_event.is_set():
                    break
                cls._stop_event.wait(timeout=1.0)

    @classmethod
    def get_status(cls) -> dict[str, Any]:
        import sys
        from .entry_edge import trial_status

        hb_row = AppSetting.objects.filter(key="trading_loop_heartbeat").first()
        hb = hb_row.value if (hb_row and isinstance(hb_row.value, dict)) else {}
        cfg = cls.get_config()

        resume_blocked = False
        # Auto-resume in-process bot thread after a backend server restart if it was left running
        if (
            "test" not in sys.argv
            and not cls.is_thread_running()
            and hb.get("state") == "running"
            and hb.get("source") == "in_process_bot"
        ):
            from .startup import reconcile_on_startup
            if reconcile_on_startup():
                return cls.start(auto_trade=cfg["auto_trade_enabled"], mode=cfg["mode"])
            resume_blocked = True

        in_process_alive = cls.is_thread_running()
        seconds_since_tick: Optional[int] = None
        external_alive = False
        last_tick_raw = hb.get("last_tick_at")
        if last_tick_raw and hb.get("state") != "stopped":
            try:
                last_dt = datetime.fromisoformat(str(last_tick_raw).replace("Z", "+00:00"))
                delta = (timezone.now() - last_dt).total_seconds()
                seconds_since_tick = max(0, int(delta))
                external_alive = seconds_since_tick <= 120
            except Exception:
                pass

        is_alive = in_process_alive or (external_alive and not resume_blocked)
        telemetry_row = AppSetting.objects.filter(key="bot_scan_telemetry").first()
        scan_telemetry = telemetry_row.value if (telemetry_row and isinstance(telemetry_row.value, dict)) else None
        log_row = AppSetting.objects.filter(key="bot_activity_log").first()
        raw_log = log_row.value if (log_row and isinstance(log_row.value, list)) else []
        activity_log = list(reversed(raw_log[-30:]))

        now_utc = timezone.now().astimezone(dt_timezone.utc)
        next_scan_at = cls._compute_next_scan_iso(now_utc) if is_alive else None

        return {
            "edgeTrial": trial_status(now_utc),
            "isAlive": is_alive,
            "resumeBlocked": resume_blocked,
            "isScanning": cls._is_scanning,
            "managedInProcess": in_process_alive,
            "secondsSinceTick": seconds_since_tick if is_alive else None,
            "autoTradeEnabled": cfg["auto_trade_enabled"],
            "mode": cfg["mode"],
            "lastTickAt": last_tick_raw,
            "lastScanAt": hb.get("last_scan_at"),
            "nextScanAt": next_scan_at,
            "lastScanOutput": hb.get("last_scan_output") or "",
            "guardian": hb.get("guardian") or {},
            "scanError": hb.get("scan_error"),
            "scanTelemetry": scan_telemetry,
            "activityLog": activity_log,
            "commandHint": r".\.venv\Scripts\python.exe backend\manage.py run_trading_loop --auto-trade",
        }
