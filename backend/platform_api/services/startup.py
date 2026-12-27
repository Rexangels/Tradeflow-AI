"""Recover an interrupted Headway demo journal before desktop bot resumption."""
import logging
from math import isclose

from django.db import transaction

from ..models import TradeLog
from . import mt5_client as gateway
from .order_execution import OrderExecutionService

log = logging.getLogger(__name__)


class JournalReader(gateway.MT5Client):
    """Never use configured credentials or switch terminals on IPC failure."""

    def connect(self, *args, **kwargs):
        return {"success": False}

    def _reconnect_once(self):
        return False


def _identity():
    terminal = gateway.mt5.terminal_info()
    account = gateway.mt5.account_info()
    identity = gateway.account_identity(account)
    if (not terminal or not terminal.connected or not identity
            or identity[1:] != ("Headway-Demo", "demo") or account.currency != "USC"):
        raise RuntimeError("Expected the matching connected Headway USC demo")
    return identity


def reconcile_on_startup():
    """The API stays available for manual recovery when automatic resume is unsafe."""
    try:
        pending = TradeLog.objects.filter(mode="mt5_demo", execution_audit__server="Headway-Demo").exclude(
            status__in=["closed", "rejected", "cancelled"])
        if not pending.exists():
            return True
        if not gateway.MT5_AVAILABLE or not gateway.mt5.initialize(timeout=5000):
            raise RuntimeError("MT5 unavailable")
        identity = _identity()
        reader = JournalReader(login="", password="", server="")
        reader._connected = True
        with transaction.atomic():
            scoped = pending.select_for_update().filter(execution_audit__account=identity[0])
            report = OrderExecutionService.sync_closed_mt5_trade_logs(client=reader, scoped_rows=scoped)
            if not report.get("complete") or _identity() != identity:
                raise RuntimeError("Incomplete or inconsistent account snapshot")
            positions = gateway.mt5.positions_get()
            orders = gateway.mt5.orders_get()
            if positions is None or orders is None or _identity() != identity:
                raise RuntimeError("Broker state unavailable")
            tickets = {f"MT5-{p.ticket}": p for p in positions}
            journal = {row.alpaca_order_id: row for row in scoped.filter(status="open")}
            ready = not orders and tickets.keys() == journal.keys() and pending.count() == len(journal)
            if ready:
                for key, row in journal.items():
                    pos = tickets[key]
                    audit = row.execution_audit
                    if (pos.magic != 100200 or pos.symbol != audit.get("broker_symbol")
                            or pos.type != (0 if row.side == "buy" else 1)
                            or not isclose(pos.volume * audit["contract_size"], row.qty)
                            or not pos.sl or not pos.tp or not isclose(pos.sl, row.stop_loss)
                            or not isclose(pos.tp, row.take_profit)):
                        ready = False
                        break
        if not ready:
            log.warning("MT5 journal requires review. Automatic resume paused.")
        return ready
    except Exception:
        log.exception("Startup reconciliation failed. Automatic resume paused.")
        return False
