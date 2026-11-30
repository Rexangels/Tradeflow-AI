import { useMutation, useQuery } from "@tanstack/react-query";
import { Send, Sparkles } from "lucide-react";
import { useEffect, useState } from "react";

import { CandlestickChart } from "../components/CandlestickChart";
import { OrderFormPanel } from "../components/trading/OrderFormPanel";
import { api } from "../lib/api";
import { useWorkspaceStore } from "../stores/workspace-store";

export function MarketDataPage() {
  const { symbol, timeframe } = useWorkspaceStore();
  const [message, setMessage] = useState(`Give me a technical breakdown for ${symbol} on ${timeframe} with indicators and key levels.`);
  const [threadId, setThreadId] = useState<string | undefined>(undefined);

  useEffect(() => {
    setThreadId(undefined);
    setMessage(`Give me a technical breakdown for ${symbol} on ${timeframe} with indicators and key levels.`);
  }, [symbol, timeframe]);

  // Queries
  const candlesQuery = useQuery({
    queryKey: ["candles", symbol, timeframe, "market-page"],
    queryFn: () => api.getCandles(symbol, timeframe, 120),
  });

  const quoteQuery = useQuery({
    queryKey: ["forex-quote", symbol],
    queryFn: () => api.getForexQuote(symbol),
    refetchInterval: 5000,
  });

  const marketStatusQuery = useQuery({
    queryKey: ["market-data-status", symbol, timeframe],
    queryFn: () => api.getMarketDataStatus(symbol, timeframe),
    refetchInterval: 60_000,
  });
  const snapshotsQuery = useQuery({
    queryKey: ["market-data-snapshots", symbol, timeframe],
    queryFn: () => api.getMarketDataSnapshots(symbol, timeframe, 5),
    refetchInterval: 60_000,
  });
  const featuresQuery = useQuery({
    queryKey: ["market-data-features", symbol, timeframe],
    queryFn: () => api.getMarketDataFeatures(symbol, timeframe, 500),
    staleTime: 30_000,
  });

  const chatMutation = useMutation({
    mutationFn: () => api.chat({ message, symbol, timeframe, threadId }),
    onSuccess: (payload) => {
      setThreadId(payload.threadId);
      setMessage("");
    },
  });

  const isJpy = symbol.includes("JPY");
  const decimals = isJpy ? 3 : 5;
  const quote = quoteQuery.data;
  const candles = candlesQuery.data ?? [];
  const candleError = candlesQuery.error ? (candlesQuery.error as Error).message : null;
  const status = marketStatusQuery.data;
  const latestFeatures = featuresQuery.data?.latest;
  const regime = featuresQuery.data?.regime;
  const latestRegime = regime?.latest;
  const formatFeature = (value: number | null, suffix = "") =>
    value === null ? "Warming up" : `${value.toFixed(2)}${suffix}`;
  const candleSource = status?.source ?? candles[0]?.source ?? "unknown";
  const isSynthetic = candleSource === "synthetic_demo";
  const sourceLabel = candleSource === "synthetic_demo"
    ? "Synthetic demo data"
    : candleSource === "mt5"
      ? "MetaTrader 5"
      : candleSource === "alpaca"
        ? "Alpaca market data"
        : "Source not verified";

  return (
    <div className="space-y-6">
      {/* Pair Header with Live Quote */}
      <section className="rounded-3xl border border-slate-800/80 bg-gradient-to-r from-slate-950 via-slate-900/60 to-slate-950 p-6 backdrop-blur shadow-lg shadow-black/20">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <span className="h-2 w-2 rounded-full bg-cyan-400 animate-pulse" />
              <p className={`text-xs font-bold uppercase tracking-[0.24em] ${isSynthetic ? "text-amber-400" : "text-cyan-400"}`}>
                {sourceLabel}
              </p>
            </div>
            <h2 className="mt-1 text-2xl font-bold text-slate-100">
              {symbol} · {timeframe} Timeframe
            </h2>
            <p className="mt-1 text-xs text-slate-400">
              Real-time candlestick charts, indicator confluence, and direct execution desk.
            </p>
            {status && (
              <p className={`mt-2 text-[11px] ${status.isRealData ? "text-emerald-300" : "text-amber-300"}`}>
                {status.isRealData
                  ? `Verified ${sourceLabel} · latest bar ${status.latestBarTime ? new Date(status.latestBarTime).toLocaleString() : "available"}`
                  : `Data verification: ${status.error ?? "not connected to a real provider"}`}
              </p>
            )}
          </div>

          {quote && (
            <div className="flex flex-wrap items-center gap-3">
              <div className="rounded-2xl border border-slate-800 bg-slate-900/80 px-4 py-2 text-center">
                <span className="text-[10px] uppercase tracking-wider text-slate-400 block font-medium">BID</span>
                <span className="font-mono text-base font-bold text-rose-400">{quote.bid.toFixed(decimals)}</span>
              </div>
              <div className="rounded-2xl border border-slate-800 bg-slate-900/80 px-4 py-2 text-center">
                <span className="text-[10px] uppercase tracking-wider text-slate-400 block font-medium">ASK</span>
                <span className="font-mono text-base font-bold text-emerald-400">{quote.ask.toFixed(decimals)}</span>
              </div>
              <div className="rounded-2xl border border-slate-800 bg-slate-900/80 px-4 py-2 text-center">
                <span className="text-[10px] uppercase tracking-wider text-slate-400 block font-medium">SPREAD</span>
                <span className="font-mono text-sm font-bold text-cyan-300">{quote.spread_pips.toFixed(1)} pips</span>
              </div>
            </div>
          )}
        </div>
      </section>

      {status?.quality && (
        <section className="rounded-2xl border border-slate-800/80 bg-slate-950/70 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">Historical Data Quality</h3>
              <p className="mt-1 text-[11px] text-slate-400">
                {status.quality.count.toLocaleString()} validated bars · checked {new Date(status.quality.checked_at).toLocaleTimeString()}
              </p>
            </div>
            <span className={`rounded-full border px-3 py-1 text-[11px] font-semibold uppercase tracking-wider ${
              status.quality.freshness === "recent"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-amber-500/30 bg-amber-500/10 text-amber-300"
            }`}>
              {status.quality.freshness === "recent" ? "Recent bar" : "Possibly stale"}
            </span>
          </div>
          <div className="mt-4 grid gap-3 sm:grid-cols-3">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <p className="text-[10px] uppercase tracking-wider text-slate-500">Latest bar age</p>
              <p className="mt-1 font-mono text-sm text-slate-100">
                {Math.round(status.quality.latest_bar_age_seconds / 60)} min
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <p className="text-[10px] uppercase tracking-wider text-slate-500">Detected gaps</p>
              <p className="mt-1 font-mono text-sm text-slate-100">
                {status.quality.gap_count} · ~{status.quality.missing_intervals_estimate} intervals
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
              <p className="text-[10px] uppercase tracking-wider text-slate-500">Quality status</p>
              <p className="mt-1 text-sm font-semibold text-emerald-300">
                {status.quality.valid ? "Schema valid" : "Invalid"}
              </p>
            </div>
          </div>
          <p className="mt-3 text-[10px] leading-relaxed text-slate-500">
            Freshness and gap counts are preliminary diagnostics. Market-session, weekend and holiday calendars are not yet applied; a reported gap is not automatically a missing-data fault.
          </p>
        </section>
      )}

      <section className="rounded-2xl border border-slate-800/80 bg-slate-950/70 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-100">Causal Research Features</h3>
            <p className="mt-1 text-[11px] text-slate-400">
              Versioned indicator and market-state inputs · no future candles used
            </p>
            {featuresQuery.data && (
              <p className="mt-1 text-[10px] text-slate-500">
                {featuresQuery.data.symbol} · {featuresQuery.data.timeframe} · {featuresQuery.data.barCount} bars · as of {new Date(featuresQuery.data.asOf).toLocaleString()}
              </p>
            )}
          </div>
          {featuresQuery.data && (
            <div className="text-right">
              <p className={`text-xs font-semibold ${featuresQuery.data.ready ? "text-emerald-300" : "text-amber-300"}`}>
                {featuresQuery.data.ready ? "Feature set ready" : "NO TRADE · insufficient history"}
              </p>
              <p className="mt-1 font-mono text-[10px] text-slate-500">
                v{featuresQuery.data.featureSetVersion} · {featuresQuery.data.requiredBars} bars required
              </p>
            </div>
          )}
        </div>
        {featuresQuery.isLoading ? (
          <p className="mt-4 text-xs text-slate-500">Calculating historical features…</p>
        ) : featuresQuery.error ? (
          <p className="mt-4 text-xs text-amber-300">
            Feature data unavailable: {(featuresQuery.error as Error).message}
          </p>
        ) : latestFeatures ? (
          <>
            <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">RSI 14</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.rsi14)}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">ATR 14</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.atr14)}</p>
                <p className="mt-1 text-[10px] text-slate-500">{formatFeature(latestFeatures.atrPct, "% of price")}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">EMA 20 / 50 Spread</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.ema20Vs50Pct, "%")}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">EMA 50 / 200 Spread</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.ema50Vs200Pct, "%")}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">20-Bar Volatility</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.volatility20Pct, "%")}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">Bollinger Width 20</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.bollingerWidth20Pct, "%")}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">Volume Z-Score 20</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.volumeZScore20)}</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">12-Bar Return</p>
                <p className="mt-1 font-mono text-sm text-slate-100">{formatFeature(latestFeatures.return12Pct, "%")}</p>
              </div>
            </div>
            <p className="mt-3 text-[10px] leading-relaxed text-slate-500">
              These are research features, not entry signals. A ready feature set only means the minimum lookback is available; it does not mean a strategy has an edge. Spread-cost features are omitted unless verified spread and pip-size inputs are explicitly supplied.
            </p>
          </>
        ) : null}
      </section>

      <section className="rounded-2xl border border-slate-800/80 bg-slate-950/70 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-100">Market Regime Classifier</h3>
            <p className="mt-1 text-[11px] text-slate-400">
              Transparent historical rules · classifier v{regime?.classifierVersion ?? "—"}
            </p>
          </div>
          {regime && (
            <div className="text-right">
              <p className={`text-sm font-semibold ${
                regime.regime === "UPTREND" || regime.regime === "DOWNTREND"
                  ? "text-cyan-300"
                  : regime.regime === "HIGH_VOLATILITY"
                    ? "text-amber-300"
                    : regime.regime === "RANGE"
                      ? "text-slate-200"
                      : "text-amber-300"
              }`}>
                {regime.regime === "UNCERTAIN" ? "UNCERTAIN · NO TRADE" : regime.regime.replaceAll("_", " ")}
              </p>
              <p className="mt-1 text-[10px] text-slate-500">
                Trend structure: {regime.trendBias.replaceAll("_", " ")}
              </p>
            </div>
          )}
        </div>
        {featuresQuery.isLoading ? (
          <p className="mt-3 text-xs text-slate-500">Classifying market conditions…</p>
        ) : regime ? (
          <>
            <p className="mt-3 text-xs leading-relaxed text-slate-300">{regime.reason}</p>
            <div className="mt-3 grid gap-3 sm:grid-cols-3">
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">Volatility rank</p>
                <p className="mt-1 font-mono text-sm text-slate-100">
                  {latestRegime?.volatilityPercentileVsHistory == null
                    ? "Not available"
                    : `${latestRegime.volatilityPercentileVsHistory.toFixed(1)}th percentile`}
                </p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">Liquidity</p>
                <p className="mt-1 text-sm text-slate-100">Not assessed</p>
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
                <p className="text-[10px] uppercase tracking-wider text-slate-500">Execution authority</p>
                <p className="mt-1 text-sm text-slate-100">None</p>
              </div>
            </div>
            <p className="mt-3 text-[10px] leading-relaxed text-slate-500">
              Regime labels describe historical conditions; they are not trade entries. High-volatility labels compare current volatility with the preceding 100 bars. Liquidity remains unassessed until reliable spread and market-depth inputs are available.
            </p>
          </>
        ) : (
          <p className="mt-3 text-xs text-amber-300">Regime classification is unavailable.</p>
        )}
      </section>

      <section className="rounded-2xl border border-slate-800/80 bg-slate-950/70 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-100">Saved Research Datasets</h3>
            <p className="mt-1 text-[11px] text-slate-400">Backtests save the exact candle payload and its SHA-256 fingerprint.</p>
          </div>
          <span className="text-[10px] uppercase tracking-wider text-slate-500">
            {snapshotsQuery.data?.length ?? 0} saved
          </span>
        </div>
        {snapshotsQuery.isLoading ? (
          <p className="mt-3 text-xs text-slate-500">Loading saved datasets…</p>
        ) : snapshotsQuery.data && snapshotsQuery.data.length > 0 ? (
          <div className="mt-3 divide-y divide-slate-800/70">
            {snapshotsQuery.data.map((snapshot) => (
              <div key={snapshot.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <p className="text-xs font-semibold text-slate-200">
                    {snapshot.symbol} · {snapshot.timeframe} · {snapshot.candleCount.toLocaleString()} bars
                  </p>
                  <p className="mt-1 text-[10px] text-slate-500">
                    {snapshot.source} · {new Date(snapshot.capturedAt).toLocaleString()}
                  </p>
                </div>
                <div className="text-left sm:text-right">
                  <p className="font-mono text-[10px] text-cyan-300" title={snapshot.contentSha256}>
                    SHA-256 {snapshot.contentSha256.slice(0, 16)}…
                  </p>
                  <p className="mt-1 text-[10px] text-slate-500">
                    {new Date(snapshot.firstBarAt).toLocaleString()} – {new Date(snapshot.lastBarAt).toLocaleString()}
                  </p>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="mt-3 text-xs text-slate-500">
            No saved dataset for this pair and timeframe yet. Run a backtest to capture one.
          </p>
        )}
      </section>

      {candleError && (
        <section className="rounded-2xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200">
          {candleError}
        </section>
      )}

      {isSynthetic && (
        <section className="rounded-2xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs text-amber-100">
          <span className="font-semibold">Demo data only.</span> These candles are generated for interface testing and cannot be used for strategy validation or order execution. Connect MT5 or Alpaca for real market data.
        </section>
      )}

      {!candleError && candles.length > 0 && candleSource === "unknown" && (
        <section className="rounded-2xl border border-slate-700 bg-slate-900/70 p-4 text-xs text-slate-300">
          Candle provenance is unavailable. Treat analysis as exploratory until the feed is refreshed from a verified provider.
        </section>
      )}

      {/* Main Chart and Side Order Panel */}
      <div className="grid gap-6 xl:grid-cols-[1.3fr_0.7fr]">
        <div className="min-w-0 space-y-6">
          {/* Candlestick Chart */}
          <div className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5 backdrop-blur">
            <CandlestickChart data={candles} />
          </div>

          {/* Candle Data Feed Table with Forex Decimal Precision */}
          <section className="overflow-hidden rounded-2xl border border-slate-800/80 bg-slate-950/70 backdrop-blur">
            <div className="border-b border-slate-800/80 px-5 py-3.5 flex items-center justify-between">
              <h3 className="font-semibold text-slate-100 text-sm">Recent Candlestick Bars</h3>
              <span className="text-xs text-slate-400 font-mono">{candles.length} Bars · {sourceLabel}</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-900/60 uppercase tracking-wider text-slate-400 border-b border-slate-800/60">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Time (UTC)</th>
                    <th className="px-4 py-2.5 font-medium text-right">Open</th>
                    <th className="px-4 py-2.5 font-medium text-right">High</th>
                    <th className="px-4 py-2.5 font-medium text-right">Low</th>
                    <th className="px-4 py-2.5 font-medium text-right">Close</th>
                    <th className="px-4 py-2.5 font-medium text-right">Volume</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/50 font-mono">
                  {candles.slice(-10).reverse().map((candle) => {
                    const isUp = candle.close >= candle.open;
                    return (
                      <tr key={candle.time} className="hover:bg-slate-900/40 transition-colors">
                        <td className="px-4 py-2.5 text-slate-400 font-sans">
                          {new Date(candle.time).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
                        </td>
                        <td className="px-4 py-2.5 text-right text-slate-300">{candle.open.toFixed(decimals)}</td>
                        <td className="px-4 py-2.5 text-right text-emerald-400">{candle.high.toFixed(decimals)}</td>
                        <td className="px-4 py-2.5 text-right text-rose-400">{candle.low.toFixed(decimals)}</td>
                        <td className={`px-4 py-2.5 text-right font-bold ${isUp ? "text-emerald-400" : "text-rose-400"}`}>
                          {candle.close.toFixed(decimals)}
                        </td>
                        <td className="px-4 py-2.5 text-right text-slate-400">{candle.volume.toLocaleString()}</td>
                      </tr>
                    );
                  })}
                  {!candlesQuery.isLoading && candles.length === 0 && (
                    <tr>
                      <td className="px-4 py-6 text-center text-slate-500 font-sans" colSpan={6}>
                        No candle data returned for this pair.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        {/* Right Column: Order Form & AI Chat */}
        <div className="min-w-0 space-y-6">
          <OrderFormPanel initialSymbol={symbol} />

          {/* AI Market Conversation */}
          <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5 backdrop-blur flex flex-col justify-between">
            <div>
              <div className="flex items-center justify-between border-b border-slate-800/80 pb-3">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-cyan-400" />
                  <h3 className="font-semibold text-slate-100 text-sm">Market Intelligence</h3>
                </div>
                <span className="text-[10px] text-cyan-400 bg-cyan-500/10 border border-cyan-500/20 px-2 py-0.5 rounded-md font-semibold">
                  {symbol}
                </span>
              </div>

              <div className="mt-3.5 space-y-2.5 max-h-72 overflow-y-auto pr-1">
                {(() => {
                  const all = chatMutation.data?.messages ?? [];
                  const shown = all.filter((m) => m.role !== "tool");
                  const tools = all.filter((m) => m.role === "tool");
                  return shown.length > 0 ? (
                    <>
                      {tools.length > 0 && (
                        <details className="rounded-xl border border-slate-800/60 bg-slate-900/40 px-3 py-2 text-[11px] text-slate-400">
                          <summary className="cursor-pointer font-semibold uppercase tracking-wider text-[10px]">
                            Market data used ({tools.length}) — expand
                          </summary>
                          {tools.map((t) => (
                            <p key={t.id} className="whitespace-pre-wrap border-t border-slate-800/60 mt-1.5 pt-1.5">
                              {t.content}
                            </p>
                          ))}
                        </details>
                      )}
                      {shown.map((entry) => (
                    <div
                      key={entry.id}
                      className={`rounded-xl p-3 text-xs leading-relaxed ${
                        entry.role === "user"
                          ? "bg-cyan-950/40 border border-cyan-800/40 text-cyan-100 ml-4"
                          : "bg-slate-900/80 border border-slate-800 text-slate-200 mr-2"
                      }`}
                    >
                      <p className="text-[10px] font-bold uppercase tracking-wider text-slate-400 mb-1">
                        {entry.role === "user" ? "You" : "TradeFlow AI"}
                      </p>
                      <p className="whitespace-pre-wrap">{entry.content}</p>
                    </div>
                      ))}
                    </>
                  ) : (
                    <div className="rounded-xl border border-dashed border-slate-800/80 p-4 text-xs text-slate-400 text-center">
                      Ask for a technical confluence read on {symbol}, key support/resistance levels, or risk limits.
                    </div>
                  );
                })()}
              </div>
            </div>

            <div className="mt-4 pt-3 border-t border-slate-800/60">
              <div className="relative flex items-center">
                <input
                  type="text"
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      chatMutation.mutate();
                    }
                  }}
                  placeholder={`Ask about ${symbol} setup...`}
                  className="w-full rounded-xl border border-slate-800 bg-slate-900 px-3.5 py-2.5 pr-10 text-xs text-slate-100 outline-none focus:border-cyan-500"
                />
                <button
                  type="button"
                  disabled={chatMutation.isPending || !message.trim()}
                  onClick={() => chatMutation.mutate()}
                  className="absolute right-2 p-1.5 rounded-lg bg-cyan-500 text-slate-950 hover:bg-cyan-400 transition-colors disabled:opacity-40"
                >
                  <Send className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
