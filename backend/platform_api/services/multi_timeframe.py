import logging
from typing import Any

from .indicators import analyze_forex_confluence
from .market_data import format_display_symbol, latest_price, normalize_symbol

logger = logging.getLogger(__name__)


class MultiTimeframeService:
    """
    Executes top-down multi-timeframe analysis.

    Two modes are supported:

    SWING (default / institutional):
        4H → Macro structural anchor (hard veto)
        1H → Momentum confirmation
        15M → Entry trigger

    INTRADAY:
        4H → Awareness context only (soft, no veto)
        1H → Macro structural anchor
        15M → Entry trigger

    The mode is passed via the `mode` parameter ("swing" | "intraday").
    """

    @classmethod
    def analyze_top_down(cls, symbol: str, mode: str = "swing", *, completed=None, quote=None) -> dict[str, Any]:
        mode = mode.lower().strip()
        if mode not in ("swing", "intraday"):
            mode = "swing"

        disp_sym = format_display_symbol(symbol)
        norm_sym = normalize_symbol(symbol)

        # ── Always fetch all three timeframes (used for context in both modes) ──
        def analyze(interval):
            if completed is None:
                return analyze_forex_confluence(disp_sym, timeframe=interval)
            if mode != "swing" or quote is None:
                raise ValueError("Historical swing decisions require a recorded execution quote")
            return analyze_forex_confluence(disp_sym, timeframe=interval,
                                             candles=completed[interval][-300:], replay=True)

        h4_analysis = analyze("4h")
        h4_direction = h4_analysis["direction"]
        h4_indicators = h4_analysis["indicators"]
        # The live quote is for execution. Do not let it repaint completed H4 bias.
        closed_h4 = h4_analysis.get("candles_series")
        h4_price = float(closed_h4[-1]["close"]) if closed_h4 else h4_analysis["current_price"]

        h1_analysis = analyze("1h")
        h1_direction = h1_analysis["direction"]
        h1_indicators = h1_analysis["indicators"]

        m15_analysis = analyze("15m")
        m15_direction = m15_analysis["direction"]
        m15_indicators = m15_analysis["indicators"]

        # ── 4H macro bias & formal regime classification (regime.py) ──
        from .regime import classify_regime
        from .trend_breakout import _calculate_atr, _calculate_ema, classify_symbol

        h4_candles = h4_analysis.get("candles_series") or []
        h4_closes = [float(c["close"]) for c in h4_candles] if h4_candles else [h4_price]
        h4_ema50_series = _calculate_ema(h4_closes, 50) if len(h4_closes) >= 2 else [h4_indicators["ema50"]]
        h4_atr_raw = _calculate_atr(h4_candles, 14) if len(h4_candles) >= 2 else [h4_indicators["atr"]]
        h4_atr_series = [v for v in h4_atr_raw if v == v]
        spec = classify_symbol(norm_sym, h4_price)

        regime_info = classify_regime(
            ema20=h4_indicators["ema20"],
            ema50=h4_indicators["ema50"],
            ema200=h4_indicators["ema200"],
            price=h4_price,
            atr=h4_indicators["atr"],
            atr_series=h4_atr_series,
            ema50_series=h4_ema50_series,
            pip_size=spec["pip_size"],
        )

        h4_is_bullish = (
            h4_price > h4_indicators["ema200"]
            and h4_indicators["ema50"] >= h4_indicators["ema200"]
        )
        h4_is_bearish = (
            h4_price < h4_indicators["ema200"]
            and h4_indicators["ema50"] <= h4_indicators["ema200"]
        )
        if h4_is_bullish:
            macro_bias_4h = "BULLISH"
        elif h4_is_bearish:
            macro_bias_4h = "BEARISH"
        else:
            macro_bias_4h = "CONSOLIDATION"

        # ── Route to the correct analysis mode ──
        if mode == "intraday":
            result = cls._analyze_intraday(
                norm_sym, disp_sym,
                h1_direction, h1_indicators, h1_analysis,
                m15_direction, m15_indicators, m15_analysis,
                macro_bias_4h, h4_indicators, h4_price, h4_analysis,
            )
        else:
            result = cls._analyze_swing(
                norm_sym, disp_sym,
                macro_bias_4h,
                h1_direction, h1_indicators, h1_analysis,
                m15_direction, m15_indicators, m15_analysis,
                h4_indicators, h4_price, h4_analysis,
                regime_info=regime_info, quote=quote,
            )

        if mode == "swing" and result["is_aligned"]:
            from .trend_breakout import confirm_swing_entry, confirmed_breakout
            reason = confirm_swing_entry(
                result["suggested_side"], h1_direction, regime_info["features"].get("slope_pips", 0),
                m15_analysis.get("candles_series") or [], m15_indicators,
            )
            latest = (m15_analysis.get("candles_series") or [{}])[-1]
            result["entry_review"] = {
                "mt5_bar": latest.get("timestamp") if latest.get("source") == "mt5" else None,
                "version": "confirmation-v1", "reason": reason,
                "eligible": reason is None and result["composite_score"] >= 65,
                "breakout_eligible": result["composite_score"] >= 65 and confirmed_breakout(
                    result["suggested_side"], h1_direction, regime_info["features"].get("slope_pips", 0),
                    m15_analysis.get("candles_series") or [],
                ),
            }
        result["mode"] = mode
        result["regime"] = regime_info["regime"]
        result["regime_permitted"] = regime_info["permitted"]
        result["regime_features"] = regime_info["features"]
        return result

    # ─────────────────────────────────────────────────────────────────────────
    # SWING MODE  (4H anchor, 1H confirm, 15M entry)
    # ─────────────────────────────────────────────────────────────────────────
    @classmethod
    def _analyze_swing(
        cls, norm_sym, disp_sym,
        macro_bias,
        h1_direction, h1_indicators, h1_analysis,
        m15_direction, m15_indicators, m15_analysis,
        h4_indicators, h4_price, h4_analysis,
        regime_info: dict | None = None, quote=None,
    ) -> dict[str, Any]:
        # Canonical rule from trend_breakout module (single source of truth).
        from .trend_breakout import evaluate_swing_alignment

        align = evaluate_swing_alignment(macro_bias, h1_direction, m15_direction)
        is_aligned = align["is_aligned"]
        rejection_reason = align["rejection"]
        confluence_quality = align["quality"]
        composite_score = align["score"]
        suggested_side = align["side"]

        m15_trigger = m15_analysis.get("trigger_type", "none")
        m15_rsi = float(m15_indicators.get("rsi", 50.0))

        # Hard regime veto on abnormal volatility expansion or non-trending chop (parity with regime.py & backtester)
        if regime_info and regime_info.get("regime") == "volatility_expansion":
            is_aligned = False
            suggested_side = None
            confluence_quality = "VOLATILITY_EXPANSION"
            composite_score = 25.0
            rejection_reason = (
                "VOLATILITY EXPANSION VETO: H4 ATR spiked into top decile (>1.5x median). "
                "Stop distances are unreliable; stand down until volatility normalizes."
            )
        elif regime_info and regime_info.get("regime") == "ranging" and is_aligned:
            is_aligned = False
            suggested_side = None
            confluence_quality = "RANGING"
            composite_score = 42.0
            rejection_reason = (
                "REGIME CHOP VETO: H4 EMA50 slope and ADX-proxy indicate ranging/chop. "
                "Trend-breakout entries paused until directional momentum returns."
            )
        elif is_aligned and m15_trigger in ("pullback_rejection", "donchian_breakout"):
            # Reward structured pullback-to-value or range-breakout entries over late momentum
            composite_score = min(96.0, composite_score + 6.0)
        elif is_aligned:
            # Bare mid-trend momentum (no EMA20/50 pullback rejection and no Donchian-20 breakout):
            # 1) Hard veto if M15 RSI is already exhausted (>68 long / <32 short) to stop chasing tops/bottoms.
            # 2) Otherwise cap score at 62.0 (CAUTION) so radar alerts fire, while autonomous execution (>=65) waits for structure.
            if (suggested_side == "buy" and m15_rsi > 68.0) or (suggested_side == "sell" and m15_rsi < 32.0):
                is_aligned = False
                suggested_side = None
                confluence_quality = "WAITING"
                composite_score = 54.0
                rejection_reason = (
                    f"EXTENSION VETO: M15 RSI ({m15_rsi:.1f}) is overextended without a pullback or breakout trigger. "
                    "Wait for an EMA20/50 value pullback or fresh Donchian breakout."
                )
            else:
                confluence_quality = "CAUTION"
                composite_score = min(composite_score, 62.0)

        entry_price, sl, tp, rr_ratio = cls._build_execution(
            norm_sym, disp_sym, is_aligned, suggested_side, m15_indicators, m15_analysis,
            h1_indicators=h1_indicators, mode="swing", quote=quote,
        )

        return {
            "symbol": disp_sym,
            "normalized_symbol": norm_sym,
            "macro_bias_4h": macro_bias,
            "h4": {
                "direction": h4_analysis["direction"],
                "confidence_pct": h4_analysis["confidence_pct"],
                "price": h4_price,
                "ema200": h4_indicators["ema200"],
                "ema50": h4_indicators["ema50"],
                "rsi": h4_indicators["rsi"],
                "role": "MACRO ANCHOR (hard veto)",
            },
            "h1": {
                "direction": h1_direction,
                "confidence_pct": h1_analysis["confidence_pct"],
                "rsi": h1_indicators["rsi"],
                "macd_histogram": h1_indicators.get("macd_hist", 0.0),
                "role": "CONFIRMATION",
            },
            "m15": {
                "direction": m15_direction,
                "confidence_pct": m15_analysis["confidence_pct"],
                "trigger_type": m15_trigger,
                "rsi": m15_indicators["rsi"],
                "atr_display": cls._atr_display(norm_sym, m15_indicators, m15_analysis),
                "atr_pips": m15_analysis["atr_pips"],
                "role": "ENTRY TRIGGER",
            },
            "is_aligned": is_aligned,
            "confluence_quality": confluence_quality,
            "composite_score": composite_score,
            "rejection_reason": rejection_reason,
            "suggested_side": suggested_side,
            "entry_price": entry_price,
            "stop_loss": sl,
            "take_profit": tp,
            "rr_ratio": rr_ratio,
        }

    # ─────────────────────────────────────────────────────────────────────────
    # INTRADAY MODE  (1H anchor, 15M entry, 4H = awareness context only)
    # ─────────────────────────────────────────────────────────────────────────
    @classmethod
    def _analyze_intraday(
        cls, norm_sym, disp_sym,
        h1_direction, h1_indicators, h1_analysis,
        m15_direction, m15_indicators, m15_analysis,
        macro_bias_4h, h4_indicators, h4_price, h4_analysis,
    ) -> dict[str, Any]:
        """
        Intraday top-down:  1H is the macro anchor.  15M is the entry trigger.
        4H provides context (contra-trend warning) but never blocks a trade.
        """
        # 1H macro bias (EMA stack on 1H chart)
        h1_price = h1_analysis["current_price"]
        h1_ema200 = h1_indicators["ema200"]
        h1_ema50 = h1_indicators["ema50"]

        h1_is_bullish = h1_price > h1_ema200 and h1_ema50 >= h1_ema200
        h1_is_bearish = h1_price < h1_ema200 and h1_ema50 <= h1_ema200

        if h1_is_bullish:
            intraday_bias = "BULLISH"
        elif h1_is_bearish:
            intraday_bias = "BEARISH"
        else:
            intraday_bias = "CONSOLIDATION"

        # 4H contra-trend awareness (soft warning only — no veto)
        h4_contra_warning = None
        if macro_bias_4h == "BEARISH" and intraday_bias == "BULLISH":
            h4_contra_warning = (
                "⚠️ 4H CONTEXT: Macro trend is BEARISH. "
                "This intraday long runs against the higher timeframe. "
                "Use tighter risk. Consider reducing position size."
            )
        elif macro_bias_4h == "BULLISH" and intraday_bias == "BEARISH":
            h4_contra_warning = (
                "⚠️ 4H CONTEXT: Macro trend is BULLISH. "
                "This intraday short runs against the higher timeframe. "
                "Use tighter risk. Consider reducing position size."
            )

        is_aligned = False
        rejection_reason = None
        confluence_quality = "POOR"
        composite_score = 30.0

        if intraday_bias == "BULLISH":
            if m15_direction == "long":
                is_aligned = True
                # Score: excellent if 4H also agrees, good if neutral, caution if against
                if macro_bias_4h == "BULLISH":
                    confluence_quality = "EXCELLENT"
                    composite_score = 92.0
                elif macro_bias_4h == "CONSOLIDATION":
                    confluence_quality = "GOOD"
                    composite_score = 75.0
                else:  # 4H bearish — tradeable but flagged
                    confluence_quality = "CAUTION"
                    composite_score = 62.0
            elif m15_direction == "short":
                rejection_reason = (
                    "COUNTER-TREND TRAP: M15 Short contradicts the 1H Bullish intraday structure. "
                    "Wait for a long pullback entry on 15M."
                )
                confluence_quality = "CONFLICTED"
                composite_score = 35.0
            else:
                rejection_reason = (
                    "WAITING: 1H trend is Bullish but 15M has not triggered a long entry yet. "
                    "Wait for 15M momentum to confirm."
                )
                confluence_quality = "WAITING"
                composite_score = 52.0

        elif intraday_bias == "BEARISH":
            if m15_direction == "short":
                is_aligned = True
                if macro_bias_4h == "BEARISH":
                    confluence_quality = "EXCELLENT"
                    composite_score = 92.0
                elif macro_bias_4h == "CONSOLIDATION":
                    confluence_quality = "GOOD"
                    composite_score = 75.0
                else:  # 4H bullish — tradeable but flagged
                    confluence_quality = "CAUTION"
                    composite_score = 62.0
            elif m15_direction == "long":
                rejection_reason = (
                    "COUNTER-TREND TRAP: M15 Long contradicts the 1H Bearish intraday structure. "
                    "Wait for a short pullback entry on 15M."
                )
                confluence_quality = "CONFLICTED"
                composite_score = 35.0
            else:
                rejection_reason = (
                    "WAITING: 1H trend is Bearish but 15M has not triggered a short entry yet. "
                    "Wait for 15M momentum to confirm."
                )
                confluence_quality = "WAITING"
                composite_score = 52.0

        else:
            rejection_reason = (
                "RANGING: 1H timeframe is in consolidation. "
                "No clear intraday direction. Avoid new entries."
            )
            confluence_quality = "RANGING"
            composite_score = 42.0

        m15_trigger = m15_analysis.get("trigger_type", "none")
        m15_rsi = float(m15_indicators.get("rsi", 50.0))
        if is_aligned and m15_trigger not in ("pullback_rejection", "donchian_breakout"):
            if (intraday_bias == "BULLISH" and m15_rsi > 68.0) or (intraday_bias == "BEARISH" and m15_rsi < 32.0):
                is_aligned = False
                confluence_quality = "WAITING"
                composite_score = 54.0
                rejection_reason = (
                    f"EXTENSION VETO: M15 RSI ({m15_rsi:.1f}) is overextended without a pullback or breakout trigger."
                )
            else:
                confluence_quality = "CAUTION"
                composite_score = min(composite_score, 62.0)

        suggested_side = (
            "buy" if (is_aligned and intraday_bias == "BULLISH")
            else "sell" if (is_aligned and intraday_bias == "BEARISH")
            else None
        )

        entry_price, sl, tp, rr_ratio = cls._build_execution(
            norm_sym, disp_sym, is_aligned, suggested_side, m15_indicators, m15_analysis,
            h1_indicators=h1_indicators, mode="intraday",
        )

        return {
            "symbol": disp_sym,
            "normalized_symbol": norm_sym,
            "macro_bias_4h": macro_bias_4h,
            "intraday_bias_1h": intraday_bias,
            "h4_contra_warning": h4_contra_warning,
            "h4": {
                "direction": h4_analysis["direction"],
                "confidence_pct": h4_analysis["confidence_pct"],
                "price": h4_price,
                "ema200": h4_indicators["ema200"],
                "ema50": h4_indicators["ema50"],
                "rsi": h4_indicators["rsi"],
                "role": "AWARENESS CONTEXT (no veto)",
            },
            "h1": {
                "direction": h1_direction,
                "confidence_pct": h1_analysis["confidence_pct"],
                "rsi": h1_indicators["rsi"],
                "ema200": h1_ema200,
                "ema50": h1_ema50,
                "macd_histogram": h1_indicators.get("macd_hist", 0.0),
                "role": "INTRADAY MACRO ANCHOR",
            },
            "m15": {
                "direction": m15_direction,
                "confidence_pct": m15_analysis["confidence_pct"],
                "rsi": m15_indicators["rsi"],
                "atr_display": cls._atr_display(norm_sym, m15_indicators, m15_analysis),
                "atr_pips": m15_analysis["atr_pips"],
                "role": "ENTRY TRIGGER",
            },
            "is_aligned": is_aligned,
            "confluence_quality": confluence_quality,
            "composite_score": composite_score,
            "rejection_reason": rejection_reason,
            "suggested_side": suggested_side,
            "entry_price": entry_price,
            "stop_loss": sl,
            "take_profit": tp,
            "rr_ratio": rr_ratio,
        }

    # ─────────────────────────────────────────────────────────────────────────
    # Shared helpers
    # ─────────────────────────────────────────────────────────────────────────
    @classmethod
    def _atr_display(cls, norm_sym: str, m15_indicators: dict, m15_analysis: dict) -> str:
        is_crypto = any(c in norm_sym for c in ("BTC", "ETH", "SOL", "XRP", "DOGE", "LTC", "ADA", "BNB", "XAU", "XAG"))
        atr_raw = m15_indicators.get("atr", 0.0015)
        return f"${atr_raw:.2f}" if is_crypto else f"{m15_analysis['atr_pips']} pips"

    @classmethod
    def _build_execution(
        cls,
        norm_sym: str, disp_sym: str,
        is_aligned: bool, suggested_side: str | None,
        m15_indicators: dict, m15_analysis: dict,
        h1_indicators: dict | None = None,
        mode: str = "swing", quote=None,
    ) -> tuple:
        """Returns (entry_price, stop_loss, take_profit, rr_ratio) anchored to H1 ATR + M15 swing structure."""
        if not (is_aligned and suggested_side):
            return None, None, None, 0.0

        from .market_data import get_forex_quote
        if quote is None:
            quote = get_forex_quote(disp_sym)
        from .trend_breakout import execution_levels
        return execution_levels(norm_sym, suggested_side, m15_indicators, m15_analysis,
                                h1_indicators, mode, quote)
