"""Persist before submission and reconcile only broker-confirmed cumulative fills."""
from math import isfinite
from django.db import transaction
from django.utils import timezone
from platform_api.models import TradeLog


def positive(value):
    try:
        number = float(value)
        return number if isfinite(number) and number > 0 else None
    except (TypeError, ValueError):
        return None


def transition(row, status, **details):
    events = row.execution_audit.get("events", [])
    event = {"at": timezone.now().isoformat(), "state": status, **details}
    row.execution_audit = {**row.execution_audit, "events": [*events, event]}
    row.status = status
    row.save()


def protected(row, snapshot):
    opposite = "sell" if row.side == "buy" else "buy"
    legs = [leg for leg in snapshot.get("legs") or []
            if leg.get("status") in ("new", "accepted") and leg.get("side") == opposite
            and positive(leg.get("qty")) == row.qty and not positive(leg.get("filled_qty"))]
    return (any(positive(leg.get("stop_price")) == row.stop_loss for leg in legs)
            and (not row.take_profit or any(leg.get("type") == "limit" and
                 positive(leg.get("limit_price")) == row.take_profit for leg in legs)))


@transaction.atomic
def reconcile_entry(pk, snapshot):
    row = TradeLog.objects.select_for_update().get(pk=pk)
    # The original entry remains fully filled after a partial exit. Never restore its full size.
    if row.execution_audit.get("closed_units") or row.status in ("closed", "closing", "cancelled", "rejected"):
        return row
    oid = snapshot.get("id")
    if not oid or (row.alpaca_order_id and oid != row.alpaca_order_id):
        raise ValueError("Broker order mismatch")
    if (snapshot.get("client_order_id") != row.intent_key or snapshot.get("side") != row.side
            or snapshot.get("symbol", "").replace("/", "") != row.symbol.replace("/", "")):
        raise ValueError("Broker intent mismatch")
    row.alpaca_order_id = oid
    status = snapshot.get("status")
    qty = positive(snapshot.get("filled_qty"))
    price = positive(snapshot.get("filled_avg_price"))
    requested = row.execution_audit["approved_units"]
    if snapshot.get("filled_qty") is not None and qty is None and str(snapshot["filled_qty"]) not in ("0", "0.0"):
        state = "uncertain"
    elif not qty and not row.qty:
        state = {"canceled": "cancelled", "expired": "cancelled", "rejected": "rejected",
                 "accepted": "accepted", "new": "accepted", "pending_new": "submitted"}.get(status, "uncertain")
    elif not qty or qty < row.qty or qty > requested or not price:
        state = "uncertain"
    else:
        row.qty, row.entry_price = qty, price
        verified = protected(row, snapshot)
        row.execution_audit["protection_verified"] = verified
        if qty < requested:
            state = "partial"
        elif status != "filled":
            state = "uncertain"
        else:
            state = "open" if verified else "unprotected"
    transition(row, state, broker_status=status, units=qty, price=price)
    return row


@transaction.atomic
def reconcile_exit(pk, snapshot):
    row = TradeLog.objects.select_for_update().get(pk=pk)
    if row.status != "closing" or snapshot.get("id") != row.execution_audit.get("close_id") or not snapshot.get("id"):
        return row
    if (snapshot.get("side") != ("sell" if row.side == "buy" else "buy")
            or snapshot.get("symbol", "").replace("/", "") != row.symbol.replace("/", "")):
        raise ValueError("Close does not match position")
    quantity = positive(snapshot.get("filled_qty"))
    price = positive(snapshot.get("filled_avg_price"))
    if not quantity or not price:
        if snapshot.get("status") in ("rejected", "canceled", "expired"):
            transition(row, "unprotected", reason="Close rejected or cancelled. Verify protection.")
        return row
    before = row.execution_audit["close_units"]
    if quantity > row.execution_audit.get("target_units", before) or quantity < row.execution_audit.get("closed_units", 0):
        return row
    sign = 1 if row.side == "buy" else -1
    row.execution_audit["closed_units"] = quantity
    row.execution_audit["protection_verified"] = False
    row.realized_pnl = round(row.execution_audit.get("prior_pnl", 0) + (price - row.entry_price) * quantity * sign, 8)
    row.pnl_source = "broker_fill"
    if quantity == before:
        row.exit_price = price
        row.closed_at = timezone.now()
        row.qty = before
        state = "closed"
    else:
        row.qty = before - quantity
        state = "unprotected" if quantity == row.execution_audit.get("target_units") or snapshot.get("status") in ("canceled", "expired") else "closing"
    transition(row, state, cumulative=quantity, price=price)
    return row
