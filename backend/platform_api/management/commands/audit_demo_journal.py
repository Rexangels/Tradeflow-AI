from __future__ import annotations

from collections import defaultdict
from typing import Any

from django.core.management.base import BaseCommand

from platform_api.models import TradeLog
from platform_api.services.order_execution import OrderExecutionService


DEMO_GATE_MIN_TRADES = 50


def _bucket_stats(trades: list[TradeLog]) -> dict[str, Any]:
    pnls = [float(t.realized_pnl or 0.0) - float(t.fee_paid or 0.0) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    win_rate = round((len(wins) / len(pnls)) * 100.0, 1) if pnls else 0.0
    net_pnl = round(sum(pnls), 2)
    expectancy = round(net_pnl / len(pnls), 2) if pnls else 0.0
    return {
        "count": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "pf": pf,
        "net_pnl": net_pnl,
        "expectancy_usd": expectancy,
    }


def _has_verified_protection(trade: TradeLog) -> bool:
    audit = trade.execution_audit if isinstance(trade.execution_audit, dict) else {}
    protection = audit.get("broker_protection") if isinstance(audit, dict) else {}
    return isinstance(protection, dict) and protection.get("verified") is True


class Command(BaseCommand):
    help = (
        "Audit closed demo/live TradeLog results against the 50-trade Demo Graduation Gate, "
        "broken down by symbol, regime, session, and exit reason."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--mode",
            default="mt5_demo",
            help="Filter by TradeLog.mode (e.g. mt5_demo, paper, mt5_live, or all).",
        )
        parser.add_argument(
            "--sync",
            action="store_true",
            help="Attempt to sync newly closed MT5 trades before auditing.",
        )

    def handle(self, *args, **options):
        if options["sync"]:
            try:
                sync_res = OrderExecutionService.sync_closed_mt5_trade_logs()
                self.stdout.write(f"MT5 close sync: {sync_res}")
            except Exception as exc:
                self.stdout.write(f"MT5 close sync skipped: {exc}")

        qs = TradeLog.objects.filter(status="closed", realized_pnl__isnull=False).order_by("closed_at", "created_at")
        mode = (options["mode"] or "all").strip().lower()
        if mode != "all":
            qs = qs.filter(mode=mode)

        trades = list(qs.prefetch_related("signals"))
        total = len(trades)
        verified_trades = [t for t in trades if _has_verified_protection(t)]
        self.stdout.write(f"\n=== TradeFlow AI Demo Journal Audit (mode={mode}) ===")
        if mode == "mt5_demo":
            self.stdout.write(
                f"Demo Gate Progress: {len(verified_trades)} / {DEMO_GATE_MIN_TRADES} closed trades "
                f"with verified broker protection ({total} total closed)"
            )
        else:
            self.stdout.write(f"Closed trades with recorded outcomes: {total}")

        if total == 0:
            self.stdout.write("No closed trades logged yet. Keep running demo trades and re-run this command.")
            return

        overall = _bucket_stats(trades)
        verified_stats = _bucket_stats(verified_trades)
        if mode != "mt5_demo":
            gate_verdict = "Not evaluated. Only mt5_demo results count toward demo graduation."
        elif len(verified_trades) < DEMO_GATE_MIN_TRADES:
            gate_verdict = (
                f"COLLECTING DATA ({DEMO_GATE_MIN_TRADES - len(verified_trades)} more "
                "verified-protection demo trades needed)"
            )
        elif verified_stats["net_pnl"] > 0 and verified_stats["pf"] >= 1.20:
            gate_verdict = "PASS — Eligible for Micro Live (Gate 3)"
        else:
            gate_verdict = "FAIL — Do NOT move to live capital yet (cut losing pairs/triggers first)"

        self.stdout.write(
            f"Overall: Net PnL ${overall['net_pnl']:+.2f} | Win Rate {overall['win_rate']}% | "
            f"PF {overall['pf']:.2f} | Expectancy ${overall['expectancy_usd']:+.2f}/trade"
        )
        self.stdout.write(
            f"Verified-protection subset: {verified_stats['count']} | Net after fees "
            f"${verified_stats['net_pnl']:+.2f} | PF {verified_stats['pf']:.2f} | "
            f"Expectancy ${verified_stats['expectancy_usd']:+.2f}/trade"
        )
        self.stdout.write("Recorded fee_paid is subtracted from realized_pnl for all journal statistics.")
        self.stdout.write(f"Verdict: {gate_verdict}\n")

        def _print_group(title: str, key_fn):
            groups: dict[str, list[TradeLog]] = defaultdict(list)
            for t in trades:
                groups[key_fn(t) or "unknown"].append(t)
            self.stdout.write(f"-- By {title} --")
            self.stdout.write(f"{'Group':<18} {'Trades':>6} {'Win%':>6} {'PF':>6} {'Net PnL':>10} {'Exp/Trd':>9}")
            for label, items in sorted(groups.items(), key=lambda kv: -_bucket_stats(kv[1])["net_pnl"]):
                st = _bucket_stats(items)
                self.stdout.write(
                    f"{label:<18} {st['count']:>6} {st['win_rate']:>5.1f}% {st['pf']:>6.2f} "
                    f"${st['net_pnl']:>+8.2f} ${st['expectancy_usd']:>+7.2f}"
                )
            self.stdout.write("")

        _print_group("Symbol", lambda t: t.symbol)
        def decision_group(trade):
            for signal in trade.signals.all():
                info = signal.indicators or {}
                if signal.acted_on and info.get("source") == "scan_markets":
                    return f"{info.get('mode', '?')} {info.get('composite_score', '?')}"
            return f"snapshot {(trade.votes or {}).get('score', '?')}"

        _print_group("Entry mode and score (agreement only)", decision_group)
        _print_group("Regime", lambda t: t.regime)
        _print_group("Session", lambda t: t.session)
        _print_group("Exit Reason", lambda t: t.exit_reason)
        future_closes = sum(bool(t.closed_at and t.closed_at > t.updated_at) for t in trades)
        if future_closes:
            self.stdout.write(f"Clock warning: {future_closes} closes postdate the journal update. "
                              "Review broker timestamps before analyzing holding periods.")
