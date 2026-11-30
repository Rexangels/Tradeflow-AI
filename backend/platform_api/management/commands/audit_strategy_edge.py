from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from platform_api.defaults import DEFAULT_AGENT
from platform_api.services.backtests import run_backtest
from platform_api.services.market_data import get_candles


def _classify_edge(trades: int, pf: float, ret_pct: float, max_dd_pct: float) -> str:
    if trades >= 40 and pf >= 1.25 and ret_pct > 0 and max_dd_pct <= 15.0:
        return "PASS"
    if trades >= 10 and pf >= 1.05 and ret_pct > 0:
        return "MARGINAL"
    return "KILL"


class Command(BaseCommand):
    help = (
        "Run a multi-month out-of-sample edge audit for trend-breakout-v1 across "
        "symbols, timeframes, and +1R breakeven ON/OFF, writing docs/edge_audit_latest.md."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--symbols",
            default="XAU/USD,USD/JPY,EUR/USD,GBP/USD,BTC/USD,ETH/USD",
            help="Comma-separated list of symbols to audit.",
        )
        parser.add_argument(
            "--timeframes",
            default="1h,4h",
            help="Comma-separated list of timeframes to audit (e.g. 1h,4h,15m).",
        )
        parser.add_argument(
            "--bars",
            type=int,
            default=2000,
            help="Number of historical candles to request per (symbol, timeframe).",
        )
        parser.add_argument(
            "--balance",
            type=float,
            default=1000.0,
            help="Starting simulation balance in USD.",
        )
        parser.add_argument(
            "--output",
            default="",
            help="Optional markdown output path (defaults to docs/edge_audit_latest.md).",
        )

    def handle(self, *args, **options):
        symbols = [s.strip() for s in options["symbols"].split(",") if s.strip()]
        timeframes = [tf.strip() for tf in options["timeframes"].split(",") if tf.strip()]
        bars = max(250, int(options["bars"]))
        balance = float(options["balance"])

        agent = {
            **DEFAULT_AGENT,
            "strategies": [
                {
                    "id": "trend-breakout-v1",
                    "name": "Trend Breakout v1",
                    "description": "Formal H4/H1/M15 trend breakout strategy",
                    "enabled": True,
                }
            ],
        }

        rows: list[dict[str, Any]] = []
        errors: list[str] = []

        self.stdout.write(
            f"Auditing trend-breakout-v1 across {len(symbols)} symbols x {len(timeframes)} timeframes ({bars} bars)..."
        )

        for sym in symbols:
            for tf in timeframes:
                try:
                    candles = get_candles(sym, tf, limit=bars)
                except Exception as exc:
                    errors.append(f"{sym} {tf}: candle fetch failed ({exc})")
                    continue

                if len(candles) < 120:
                    errors.append(f"{sym} {tf}: only {len(candles)} candles available (need >= 120)")
                    continue

                for be_flag in (True, False):
                    try:
                        res = run_backtest(
                            {
                                "symbol": sym,
                                "timeframe": tf,
                                "agent": agent,
                                "settings": {
                                    "startingBalance": balance,
                                    "riskPct": 0.01,
                                    "breakevenAt1R": be_flag,
                                    "sessionFilter": "all",
                                },
                            },
                            candles,
                        )
                    except Exception as exc:
                        errors.append(f"{sym} {tf} BE={be_flag}: {exc}")
                        continue

                    m = res.get("metrics") or {}
                    wf = res.get("walkForward") or {}
                    trades = int(m.get("totalTrades") or 0)
                    win_rate = float(m.get("winRate") or 0.0)
                    pf = float(m.get("profitFactor") or 0.0)
                    ret_pct = float(m.get("totalReturnPct") or 0.0)
                    max_dd = float(m.get("maxDrawdownPct") or 0.0)
                    wf_verdict = str(wf.get("verdict") or "n/a")
                    verdict = _classify_edge(trades, pf, ret_pct, max_dd)

                    rows.append({
                        "symbol": sym,
                        "timeframe": tf,
                        "bars": len(candles),
                        "breakeven": "ON" if be_flag else "OFF",
                        "trades": trades,
                        "win_rate": win_rate,
                        "pf": pf,
                        "ret_pct": ret_pct,
                        "max_dd": max_dd,
                        "wf_verdict": wf_verdict,
                        "verdict": verdict,
                    })

        order = {"PASS": 0, "MARGINAL": 1, "KILL": 2}
        rows.sort(key=lambda r: (order.get(r["verdict"], 9), -r["pf"], -r["ret_pct"]))

        header = (
            f"{'Verdict':<9} {'Symbol':<9} {'TF':<4} {'Bars':>5} {'+1R BE':<6} "
            f"{'Trades':>6} {'Win%':>6} {'PF':>6} {'Ret%':>8} {'MaxDD%':>7} {'WF':<10}"
        )
        self.stdout.write("\n" + header)
        self.stdout.write("-" * len(header))
        for r in rows:
            self.stdout.write(
                f"{r['verdict']:<9} {r['symbol']:<9} {r['timeframe']:<4} {r['bars']:>5} {r['breakeven']:<6} "
                f"{r['trades']:>6} {r['win_rate']:>5.1f}% {r['pf']:>6.2f} {r['ret_pct']:>+7.2f}% "
                f"{r['max_dd']:>6.2f}% {r['wf_verdict']:<10}"
            )

        if errors:
            self.stdout.write("\nSkipped / Errors:")
            for err in errors:
                self.stdout.write(f"  - {err}")

        # Write markdown report
        out_path = (
            Path(options["output"])
            if options["output"]
            else Path(settings.BASE_DIR).parent / "docs" / "edge_audit_latest.md"
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        md_lines = [
            "# Strategy Edge Audit Report (`trend-breakout-v1`)",
            "",
            f"- **Generated:** {now_str}",
            f"- **Requested Bars:** {bars} | **Sim Balance:** ${balance:,.2f} | **Risk/Trade:** 1.0%",
            "- **Gate 1 PASS Criteria:** Trades ≥ 40, Profit Factor ≥ 1.25, Net Return > 0%, Max DD ≤ 15%",
            "",
            "| Verdict | Symbol | TF | Bars | +1R BE | Trades | Win% | PF | Return% | Max DD% | Walk-Forward |",
            "| :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
        ]
        for r in rows:
            md_lines.append(
                f"| **{r['verdict']}** | {r['symbol']} | {r['timeframe']} | {r['bars']} | {r['breakeven']} | "
                f"{r['trades']} | {r['win_rate']:.1f}% | {r['pf']:.2f} | {r['ret_pct']:+.2f}% | "
                f"{r['max_dd']:.2f}% | {r['wf_verdict']} |"
            )
        if errors:
            md_lines.extend(["", "## Skipped / Errors", ""])
            md_lines.extend(f"- {err}" for err in errors)
        out_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        self.stdout.write(f"\nSaved markdown report to: {out_path}")
