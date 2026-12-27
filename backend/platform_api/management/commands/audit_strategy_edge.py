from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from platform_api.defaults import DEFAULT_AGENT
from platform_api.models import Agent, BacktestRun, BacktestTrade, MarketDataSnapshot
from platform_api.services.backtests import run_backtest, _simulate_trend_breakout, validate_candles
from platform_api.services.approval import fingerprint
from platform_api.services.strategy_screener import qualified
from platform_api.services.market_data import get_candles, candle_data_source
from platform_api.services.market_data_snapshots import create_market_data_snapshot


def _classify_edge(
    trades: int,
    pf: float,
    ret_pct: float,
    max_dd_pct: float,
    walk_forward: dict[str, Any],
    *,
    holdout: dict | None = None,
    provenance_ok: bool = True,
    costs_complete: bool = True,
) -> str:
    if not holdout or not qualified(holdout):
        return "KILL"
    wf_ok = (
        walk_forward.get("available")
        and walk_forward.get("verdict") == "pass"
        and walk_forward.get("testTrades", 0) >= 40
        and walk_forward.get("netExpectancy", 0) > 0
        and int(walk_forward.get("windowCount") or 0) >= 3
        and float(walk_forward.get("averageTestReturnPct") or 0) > 0
        and float(walk_forward.get("averageTestExcessReturnPct") or 0) > 0
        and float(walk_forward.get("profitableWindowPct") or 0) >= 50
        and float(walk_forward.get("benchmarkBeatRatePct") or 0) >= 60
    )
    if (provenance_ok and costs_complete and trades >= 40 and pf >= 1.25
            and ret_pct > 0 and max_dd_pct <= 15.0 and wf_ok):
        return "PASS"
    if (provenance_ok and costs_complete and trades >= 10 and pf >= 1.05
            and ret_pct > 0 and max_dd_pct <= 20 and wf_ok):
        return "MARGINAL"
    return "KILL"


class Command(BaseCommand):
    help = (
        "Run a multi-month out-of-sample edge audit for trend-breakout-v1 across "
        "symbols, timeframes, and +1R breakeven ON/OFF, writing docs/edge_audit_latest.md."
    )

    def add_arguments(self, parser):
        parser.add_argument("--frozen-breakeven", choices=("on", "off"),
                            help="Preselect one variant before evaluating the final 20 percent.")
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
            "--spread-pips",
            type=float,
            default=None,
            help="Explicit FX spread in pips. Required for FX results to qualify for PASS/MARGINAL.",
        )
        parser.add_argument(
            "--fee-rate",
            type=float,
            default=None,
            help="Explicit round-trip fee rate as the engine's per-side notional fraction; required for FX promotion eligibility.",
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

        User = get_user_model()
        owner = User.objects.filter(is_superuser=True).order_by("id").first() or User.objects.order_by("id").first()
        if owner is None:
            raise RuntimeError("Create an application user before saving research snapshots.")
        research_agent, _ = Agent.objects.get_or_create(
            owner=owner,
            name="Quant Research Audit",
            defaults={
                "type": DEFAULT_AGENT.get("type", "template"),
                "reward_style": DEFAULT_AGENT.get("rewardStyle", "balanced"),
                "risk_tolerance": DEFAULT_AGENT.get("riskTolerance", 0.4),
                "holding_behavior": DEFAULT_AGENT.get("holdingBehavior", "swing"),
                "strategies": agent["strategies"],
            },
        )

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

                source = candle_data_source(candles)
                used_cached_snapshot = False
                if source in {"unknown", "mixed", "synthetic_demo"}:
                    normalized = sym.replace("/", "").replace("_", "").replace("-", "").upper()
                    cached_snapshot = MarketDataSnapshot.objects.filter(
                        owner=owner,
                        symbol=normalized,
                        timeframe=tf,
                        source__in=["mt5", "alpaca"], validation_report__researchEligible=True,
                    ).order_by("-retrieved_at").first()
                    if cached_snapshot is not None and len(cached_snapshot.candles) >= 120:
                        candles = cached_snapshot.candles
                        source = cached_snapshot.source
                        snapshot = cached_snapshot
                        used_cached_snapshot = True
                    else:
                        errors.append(f"{sym} {tf}: no real candle source available; synthetic/unknown bars skipped")
                        continue

                if len(candles) < 120:
                    errors.append(f"{sym} {tf}: only {len(candles)} candles available (need >= 120)")
                    continue

                is_fx = all(ch.isalpha() or ch == "/" for ch in sym) and len(sym.replace("/", "")) == 6
                is_crypto = any(asset in sym.upper().replace("/", "") for asset in ("BTC", "ETH", "SOL", "XRP", "DOGE", "LTC", "ADA", "BNB"))
                fee_rate = options["fee_rate"] if options["fee_rate"] is not None else (0.001 if is_crypto else 0.0)
                costs_complete = not is_fx or (
                    options["spread_pips"] is not None and options["fee_rate"] is not None
                )
                # Content addressing reuses the same snapshot when candles are unchanged.
                try:
                    snapshot = create_market_data_snapshot(
                        owner, sym, tf, candles,
                        metadata={"retrievedBy": "audit_strategy_edge", "requestedBars": bars},
                    )
                except Exception as exc:
                    errors.append(f"{sym} {tf}: snapshot save failed ({exc})")
                    continue

                frozen = options.get("frozen_breakeven")
                split = int(len(candles) * .8)
                for be_flag in ([frozen == "on"] if frozen else [True, False]):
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
                                    "spreadPips": options["spread_pips"] if is_fx else None,
                                    "feeRate": fee_rate,
                                },
                            },
                            candles[:split],
                        )
                        config_hash = fingerprint([sym, tf, res["validation"]["strategyVersion"],
                                                   res["settings"], candles[split]["time"]])
                        holdout = None
                        if frozen:
                            locked = _simulate_trend_breakout(sym, tf, agent,
                                {**res["settings"], "_scoreFrom": split}, validate_candles(candles))
                            metrics = locked["metrics"]
                            holdout = {**metrics, "losses": sum(t.get("profit", 0) < 0 for t in locked["trades"])}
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
                    from platform_api.services.market_data_quality import series_quality
                    quality = series_quality(candles, sym, tf)
                    provenance_ok = (quality["researchEligible"] and quality["current"]
                                     and len(candles) == bars and not used_cached_snapshot)
                    verdict = _classify_edge(
                        trades, pf, ret_pct, max_dd, wf,
                        holdout=holdout, provenance_ok=provenance_ok,
                        costs_complete=costs_complete,
                    )

                    discovery = create_market_data_snapshot(owner, sym, tf, candles[:split],
                        metadata={"retrievedBy": "audit_strategy_edge", "partition": "discovery"})
                    run_settings = dict(res.get("settings") or {})
                    run_settings.update({
                        "strategyVersion": (res.get("validation") or {}).get("strategyVersion"),
                        "breakevenAt1R": be_flag,
                        "requestedBars": bars,
                        "costsComplete": costs_complete, "discoveryEnd": candles[split-1]["time"],
                        "configHash": config_hash, "holdout": holdout,
                    })
                    run = BacktestRun.objects.create(
                        owner=owner,
                        agent=research_agent,
                        symbol=sym,
                        timeframe=tf,
                        settings=run_settings,
                        metrics=m,
                        validation={**(res.get("validation") or {}), "walkForward": wf,
                                    "auditVerdict": verdict, "snapshotSha256": discovery.content_sha256,
                                    "fullSnapshotSha256": snapshot.content_sha256},
                        equity_curve=res.get("equityCurve") or [],
                        snapshot=discovery,
                    )
                    BacktestTrade.objects.bulk_create([
                        BacktestTrade(
                            backtest_run=run,
                            type=str(t.get("type", "unknown"))[:10],
                            price=float(t.get("price") or 0),
                            executed_at=datetime.fromisoformat(str(t["time"]).replace("Z", "+00:00")),
                            quantity=float(t.get("quantity") or 0),
                            notional=float(t.get("notional") or 0),
                            fee_paid=float(t.get("feePaid") or 0),
                            profit=float(t["profit"]) if t.get("profit") is not None else None,
                            reason=str(t.get("reason", ""))[:160],
                        ) for t in (res.get("trades") or [])
                    ])

                    rows.append({
                        "symbol": sym,
                        "timeframe": tf,
                        "bars": split, "holdout": holdout, "configHash": config_hash,
                        "breakeven": "ON" if be_flag else "OFF",
                        "trades": trades,
                        "win_rate": win_rate,
                        "pf": pf,
                        "ret_pct": ret_pct,
                        "max_dd": max_dd,
                        "wf_verdict": wf_verdict,
                        "wf_return": float(wf.get("averageTestReturnPct") or 0),
                        "wf_excess": float(wf.get("averageTestExcessReturnPct") or 0),
                        "wf_profitable": float(wf.get("profitableWindowPct") or 0),
                        "wf_beat": float(wf.get("benchmarkBeatRatePct") or 0),
                        "wf_windows": int(wf.get("windowCount") or 0),
                        "source": source,
                        "data_first": str(candles[0].get("time", ""))[:10],
                        "data_last": str(candles[split-1].get("time", ""))[:10],
                        "cached": used_cached_snapshot,
                        "costs_complete": costs_complete,
                        "spread_assumption": options["spread_pips"] if is_fx else "engine default",
                        "fee_assumption": fee_rate,
                        "snapshot": str(snapshot.id),
                        "run_id": str(run.id),
                        "verdict": verdict,
                    })

        rows.sort(key=lambda r: (-r["pf"], -r["ret_pct"]))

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
            "- Only a preselected --frozen-breakeven variant can pass. The final 20% must have at least 40 trades, positive net expectancy, observed losses, PF >= 1.25 and drawdown <= 15%. Rankings use discovery data only.",
            "- **PASS Criteria:** ≥40 trades, PF ≥1.25, return >0%, max DD ≤15%, ≥3 walk-forward windows, positive average test return and excess return, ≥50% profitable windows, ≥60% benchmark-beating windows, known source, and explicit FX spread assumption.",
            "- **Cost/provenance note:** FX runs cannot qualify for PASS/MARGINAL unless both `--spread-pips` and `--fee-rate` are supplied. A supplied fee is the engine's per-side notional rate. These historical simulations are not evidence of future profitability.",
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
        if rows:
            md_lines.extend(["", "## Frozen validation", "",
                "| Pair | TF | Breakeven | Configuration | Holdout trades | Net expectancy |",
                "| --- | --- | --- | --- | ---: | ---: |"])
            for row in rows:
                test = row["holdout"] or {}
                md_lines.append(f"| {row['symbol']} | {row['timeframe']} | {row['breakeven']} | "
                                f"`{row['configHash']}` | {test.get('totalTrades', 'unseen')} | "
                                f"{test.get('expectancy', 'unseen')} |")
            md_lines.extend([
                "", "## Out-of-sample and provenance details", "",
                "| Symbol | TF | BE | Data dates | Saved snapshot fallback | WF windows | Avg test return% | Avg excess% | Profitable windows% | Beat benchmark% | Source | Cost assumptions | Snapshot | Run |",
                "| :--- | :--- | :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- | :--- |",
            ])
            md_lines.extend(
                f"| {r['symbol']} | {r['timeframe']} | {r['breakeven']} | {r['data_first']} to {r['data_last']} | {'yes' if r['cached'] else 'no'} | {r['wf_windows']} | {r['wf_return']:+.2f} | {r['wf_excess']:+.2f} | {r['wf_profitable']:.1f} | {r['wf_beat']:.1f} | {r['source']} | spread={r['spread_assumption']}; fee={r['fee_assumption']} | `{r['snapshot']}` | `{r['run_id']}` |"
                for r in rows
            )
        if errors:
            md_lines.extend(["", "## Skipped / Errors", ""])
            md_lines.extend(f"- {err}" for err in errors)
        out_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        self.stdout.write(f"\nSaved markdown report to: {out_path}")
