"""Read-only at the broker. Never resubmit pending orders on restart."""
from django.core.management.base import BaseCommand, CommandError
from platform_api.models import TradeLog
from platform_api.services.alpaca_client import get_alpaca_client
from platform_api.services.lifecycle import reconcile_entry, reconcile_exit
from platform_api.services.order_execution import OrderExecutionService


class Command(BaseCommand):
    help = "Reconcile current broker orders and report unresolved intents."

    def handle(self, *args, **options):
        if OrderExecutionService.get_active_broker() == "mt5":
            if not OrderExecutionService.sync_closed_mt5_trade_logs().get("complete"):
                raise CommandError("MT5 reconciliation unavailable")
        else:
            client = get_alpaca_client()
            rows = TradeLog.objects.filter(mode=client.mode, intent_key__isnull=False).exclude(
                status__in=["closed", "cancelled", "rejected"])
            for row in rows:
                if row.status == "closing":
                    oid = row.execution_audit.get("close_id")
                    if oid:
                        reconcile_exit(row.pk, client.get_order(oid))
                    continue
                oid = row.alpaca_order_id or client.lookup_intent(row.intent_key)["id"]
                snapshot = client.bracket_snapshot(oid)
                row = reconcile_entry(row.pk, snapshot)
                exits = [leg for leg in snapshot.get("legs") or [] if float(leg.get("filled_qty") or 0) > 0]
                if exits and row.qty and not row.execution_audit.get("closed_units"):
                    if len(exits) != 1:
                        raise CommandError("Multiple exit legs filled. Verify broker quantities.")
                    row.execution_audit.update(close_id=exits[0]["id"], close_units=row.qty)
                    claimed = TradeLog.objects.filter(pk=row.pk, status=row.status).update(
                        execution_audit=row.execution_audit, status="closing")
                    if claimed:
                        reconcile_exit(row.pk, exits[0])
        pending = TradeLog.objects.exclude(status__in=["closed", "cancelled", "rejected", "open"])
        if pending.exists():
            raise CommandError(f"{pending.count()} unresolved intents. Inspect broker records before routing.")
