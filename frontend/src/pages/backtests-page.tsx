import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  Bot,
  CheckCircle2,
  Compass,
  FlaskConical,
  Play,
  Rocket,
  ShieldAlert,
  Sparkles,
  TrendingDown,
  TrendingUp,
} from "lucide-react";

import { CandlestickChart } from "../components/CandlestickChart";
import { MarkdownRenderer } from "../components/ui/MarkdownRenderer";
import { api } from "../lib/api";
import { api, type StrategyScreenerResponse } from "../lib/api";
import { queryClient } from "../lib/query-client";
import { useWorkspaceStore } from "../stores/workspace-store";
import type {
  BacktestMetrics,
  BacktestWalkForward,
  EquityPoint,
  ExecutedTrade,
} from "../shared";

const DEFAULT_BACKTEST_BRIEF =
  "Give me a plain-English verdict on this backtest: should I trade this pair with the Auto-Bot, which setup triggers worked or failed, and what single change should I test next?";

type BacktestTab = "overview" | "replay" | "stress" | "ai";

type BacktestAssistantRequest = {
  message: string;
  tradeId?: string;
  replayTime?: string;
  playbackIndex?: number;
};

type TriggerRow = {
  trades: number;
  wins: number;
  netProfit: number;
  winRatePct: number;
};

type DiagnosticsBag = {
  parityMode?: string;
  triggerBreakdown?: Record<string, TriggerRow>;
  monteCarlo?: {
    available?: boolean;
    paths?: number;
    medianProfit?: number;
    p5Profit?: number;
    probProfitable?: number;
    note?: string;
  };
  excursion?: {
    avgMfeR?: number;
    avgMaeR?: number;
    winnersThatWentMinus1R?: number;
    losersThatReachedPlus1R?: number;
    count?: number;
  };
  sensitivity?: {
    available?: boolean;
    fragile?: boolean;
    note?: string;
    rows?: Array<{
      atrStopMultiplier: number;
      rewardRiskMultiple: number;
      totalReturnPct?: number;
      totalTrades?: number;
      profitFactor?: number;
      maxDrawdownPct?: number;
      error?: string;
    }>;
  };
};

function isCryptoSymbol(sym: string): boolean {
  const clean = sym.replace(/[^A-Z]/gi, "").toUpperCase();
  return ["BTC", "ETH", "SOL", "XRP", "DOGE", "LTC", "ADA", "BNB"].some((c) => clean.startsWith(c));
}

function isForexSymbol(sym: string): boolean {
  const clean = sym.replace(/[^A-Z]/gi, "").toUpperCase();
  return clean.length === 6 && !isCryptoSymbol(sym);
}

function formatAssetPrice(price: number, symbol: string): string {
  const upper = symbol.toUpperCase();
  if (isCryptoSymbol(symbol) || price >= 500) {
    return `$${price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }
  if (upper.includes("JPY")) {
    return price.toFixed(3);
  }
  return price.toFixed(5);
}

function formatMoney(value: number): string {
  const sign = value > 0 ? "+" : value < 0 ? "-" : "";
  return `${sign}$${Math.abs(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function BacktestsPage() {
  const { symbol, timeframe, selectedAgent, latestBacktest, setLatestBacktest, setSelectedAgent } =
  const { symbol, timeframe, selectedAgent, latestBacktest, setSymbol, setLatestBacktest, setSelectedAgent } =
    useWorkspaceStore();

  // Editable backtest configuration (defaults tailored to realistic FX vs Crypto costs)
  const [startingBalance, setStartingBalance] = useState(500);
  const [riskPctInput, setRiskPctInput] = useState(1.0); // percent (e.g. 1.0 = 1%)
  const [rrMultiple, setRrMultiple] = useState(2.0);
  const [atrStopMult, setAtrStopMult] = useState(1.5);
  const [candleLimit, setCandleLimit] = useState(1500);
  const [breakevenAt1R, setBreakevenAt1R] = useState(true);
  const [sessionFilter, setSessionFilter] = useState<"london_ny" | "all">("london_ny");
  const [screenerResult, setScreenerResult] = useState<StrategyScreenerResponse | null>(null);
  const [promoteFeedback, setPromoteFeedback] = useState<string | null>(null);

  const [activeTab, setActiveTab] = useState<BacktestTab>("overview");
  const [playbackIndex, setPlaybackIndex] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);
  const [backtestMessage, setBacktestMessage] = useState(DEFAULT_BACKTEST_BRIEF);
  const [backtestThreadId, setBacktestThreadId] = useState<string | undefined>(undefined);
  const [selectedReplayTradeId, setSelectedReplayTradeId] = useState<string | null>(null);

  const agentsQuery = useQuery({ queryKey: ["agents"], queryFn: api.getAgents });
  const recentBacktestsQuery = useQuery({ queryKey: ["backtests"], queryFn: api.getBacktests });
  const candlesQuery = useQuery({
    queryKey: ["candles", symbol, timeframe, candleLimit],
    queryFn: () => api.getCandles(symbol, timeframe, candleLimit),
  });

  useEffect(() => {
    if (!selectedAgent && agentsQuery.data?.length) {
      setSelectedAgent(agentsQuery.data[0] ?? null);
    }
  }, [agentsQuery.data, selectedAgent, setSelectedAgent]);

  useEffect(() => {
    const candleCount = candlesQuery.data?.length ?? 0;
    if (!candleCount) {
      setPlaybackIndex(0);
      setIsPlaying(false);
      return;
    }
    setPlaybackIndex(candleCount - 1);
    setIsPlaying(false);
  }, [candlesQuery.data, latestBacktest?.id]);

  useEffect(() => {
    setBacktestThreadId(undefined);
    setBacktestMessage(DEFAULT_BACKTEST_BRIEF);
    setSelectedReplayTradeId(null);
  }, [latestBacktest?.id]);

  useEffect(() => {
    if (!isPlaying) return;
    const candleCount = candlesQuery.data?.length ?? 0;
    if (candleCount === 0 || playbackIndex >= candleCount - 1) {
      setIsPlaying(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setPlaybackIndex((current) => Math.min(candleCount - 1, current + 1));
    }, 450);
    return () => window.clearTimeout(timer);
  }, [candlesQuery.data, isPlaying, playbackIndex]);

  const isFx = isForexSymbol(symbol);
  // Realistic execution costs: Exness Standard FX is spread-only (0% commission) + ~1 pip slippage;
  // Crypto exchanges charge ~0.10% maker/taker fee + 0.05% slippage.
  const effectiveFeeRate = isFx ? 0.0 : 0.001;
  const effectiveSlippageRate = isFx ? 0.0001 : 0.0005;

  const runBacktestMutation = useMutation({
    mutationFn: async () => {
      if (!selectedAgent) {
        throw new Error("Select an agent first.");
      }
      const { id, createdAt, updatedAt, ...agentPayload } = selectedAgent;
      void createdAt;
      void updatedAt;
      return api.runBacktest({
        symbol,
        timeframe,
        limit: candleLimit,
        agent: {
          ...agentPayload,
          id,
        },
        settings: {
          startingBalance: Math.max(10, startingBalance),
          feeRate: effectiveFeeRate,
          slippageRate: effectiveSlippageRate,
          positionSizeFraction: 0.95,
          riskPct: Math.min(0.05, Math.max(0.001, riskPctInput / 100)),
          atrStopMultiplier: atrStopMult,
          rewardRiskMultiple: rrMultiple,
          allowShort: true,
          breakevenAt1R,
          oppositeSignalExit: false,
          sessionFilter,
        },
      });
    },
    onSuccess: (result) => {
      setLatestBacktest(result);
      setActiveTab("overview");
      void queryClient.invalidateQueries({ queryKey: ["backtests"] });
    },
  });

  const screenerMutation = useMutation({
    mutationFn: () =>
      api.runStrategyScreener({
        timeframe,
        limit: candleLimit,
        startingBalance: Math.max(10, startingBalance),
        riskPct: Math.min(0.05, Math.max(0.001, riskPctInput / 100)),
        atrStopMultiplier: atrStopMult,
        rewardRiskMultiple: rrMultiple,
        breakevenAt1R,
        sessionFilter,
      }),
    onSuccess: (data) => {
      setScreenerResult(data);
      setPromoteFeedback(null);
    },
  });

  const promoteMutation = useMutation({
    mutationFn: (payload: { symbols: string[]; playbook?: string }) =>
      api.promoteScreenerWinners({
        symbols: payload.symbols,
        playbook: payload.playbook,
        sessionFilter,
        pauseOthers: true,
      }),
    onSuccess: (data) => {
      setPromoteFeedback(
        `Promoted ${data.promotedSymbols.join(", ")} to your active Auto-Bot watchlist (failing pairs paused).`,
      );
      void queryClient.invalidateQueries({ queryKey: ["forex-pairs"] });
    },
  });

  const backtestChatMutation = useMutation({
    mutationFn: (request: BacktestAssistantRequest) => {
      if (!latestBacktest) {
        throw new Error("Run a backtest first so the AI can explain that specific result.");
      }
      return api.chat({
        message: request.message,
        symbol: latestBacktest.symbol,
        timeframe: latestBacktest.timeframe,
        agentId: latestBacktest.agent.id,
        backtestId: latestBacktest.id,
        threadId: backtestThreadId,
        tradeId: request.tradeId,
        replayTime: request.replayTime,
        playbackIndex: request.playbackIndex,
      });
    },
    onSuccess: (payload) => {
      setBacktestThreadId(payload.threadId);
    },
  });

  const chartData = candlesQuery.data ?? [];
  const metrics = latestBacktest?.metrics;
  const walkForward = latestBacktest?.walkForward;
  const modelAnalysis = latestBacktest?.modelAnalysis;
  const diagnostics = (latestBacktest?.validation?.diagnostics ?? {}) as DiagnosticsBag;
  const playbackTime = chartData[playbackIndex]?.time;

  const playedTrades = useMemo(() => {
    if (!latestBacktest || !playbackTime) {
      return latestBacktest?.trades ?? [];
    }
    return latestBacktest.trades.filter((trade) => trade.time <= playbackTime);
  }, [latestBacktest, playbackTime]);

  const selectedReplayTrade = useMemo(
    () => playedTrades.find((trade) => trade.id === selectedReplayTradeId) ?? null,
    [playedTrades, selectedReplayTradeId],
  );

  useEffect(() => {
    if (selectedReplayTradeId && !playedTrades.some((trade) => trade.id === selectedReplayTradeId)) {
      setSelectedReplayTradeId(null);
    }
  }, [playedTrades, selectedReplayTradeId]);

  const verdict = useMemo(
    () => (metrics ? evaluateBacktestVerdict(metrics, latestBacktest?.symbol ?? symbol) : null),
    [metrics, latestBacktest?.symbol, symbol],
  );

  const takeaways = useMemo(
    () =>
      metrics
        ? buildPlainTakeaways(metrics, latestBacktest?.symbol ?? symbol, walkForward, diagnostics)
        : [],
    [metrics, latestBacktest?.symbol, symbol, walkForward, diagnostics],
  );

  const submitBacktestQuestion = (request: BacktestAssistantRequest) => {
    setBacktestMessage(request.message);
    setActiveTab("ai");
    backtestChatMutation.mutate(request);
  };

  const breakevenWinRatePct = (100 / (1 + rrMultiple)).toFixed(1);
  const triggerEntries = Object.entries(diagnostics.triggerBreakdown ?? {});
  const runSymbol = latestBacktest?.symbol ?? symbol;
  const runStartingBalance = latestBacktest?.settings?.startingBalance ?? startingBalance;

  return (
    <div className="min-w-0 space-y-5">
      {/* 1. CLEAN EXPERIMENT SETUP BAR */}
      <section className="rounded-3xl border border-slate-800/80 bg-gradient-to-r from-slate-950 via-slate-900/60 to-slate-950 p-5 backdrop-blur">
        <div className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-800/80 pb-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <FlaskConical className="h-4 w-4 text-cyan-400" />
              <span className="text-[11px] font-bold uppercase tracking-[0.22em] text-cyan-400">
                Strategy Backtesting Lab
              </span>
              <span className="rounded-full border border-slate-700 bg-slate-900 px-2.5 py-0.5 text-[10px] font-semibold text-slate-300">
                {isFx
                  ? "Forex Cost Model: 0% Fee + Spread + 1 pip Slip"
                  : "Crypto Cost Model: 0.10% Fee + Spread + 0.05% Slip"}
              </span>
            </div>
            <h2 className="mt-1 text-xl font-bold text-slate-100 sm:text-2xl">
              Test {symbol} on {timeframe} Before Risking Capital
            </h2>
            <p className="mt-1 text-xs text-slate-400">
              Simulates your exact Trend Breakout rules on real historical candles, then scores whether this pair is worth enabling on your Auto-Bot.
            </p>
          </div>

          <button
            type="button"
            disabled={runBacktestMutation.isPending}
            onClick={() => runBacktestMutation.mutate()}
            className="inline-flex items-center gap-2 rounded-2xl bg-gradient-to-r from-emerald-400 to-cyan-400 px-5 py-3 text-sm font-bold text-slate-950 shadow-lg shadow-emerald-500/20 hover:from-emerald-300 hover:to-cyan-300 transition-all disabled:opacity-50"
          >
            <Play className="h-4 w-4 fill-current" />
            {runBacktestMutation.isPending ? "Running Simulation..." : "Run Backtest"}
          </button>
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              disabled={screenerMutation.isPending}
              onClick={() => screenerMutation.mutate()}
              className="inline-flex items-center gap-2 rounded-2xl border border-cyan-400/40 bg-cyan-500/15 px-4 py-3 text-xs font-bold text-cyan-200 hover:bg-cyan-500/25 transition-all disabled:opacity-50"
            >
              <Compass className={`h-4 w-4 ${screenerMutation.isPending ? "animate-spin" : ""}`} />
              {screenerMutation.isPending ? "Scanning All Pairs × 4 Playbooks..." : "Find Edge Across All Pairs"}
            </button>
            <button
              type="button"
              disabled={runBacktestMutation.isPending}
              onClick={() => runBacktestMutation.mutate()}
              className="inline-flex items-center gap-2 rounded-2xl bg-gradient-to-r from-emerald-400 to-cyan-400 px-5 py-3 text-sm font-bold text-slate-950 shadow-lg shadow-emerald-500/20 hover:from-emerald-300 hover:to-cyan-300 transition-all disabled:opacity-50"
            >
              <Play className="h-4 w-4 fill-current" />
              {runBacktestMutation.isPending ? "Running Simulation..." : "Run Backtest"}
            </button>
          </div>
        </div>

        {/* Compact Editable Parameters Row */}
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-6">
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-7">
          <label className="block space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Strategy Agent
            </span>
            <select
              aria-label="Strategy Agent"
              value={selectedAgent?.id ?? ""}
              onChange={(event) => {
                const agent = agentsQuery.data?.find((item) => item.id === event.target.value) ?? null;
                setSelectedAgent(agent);
              }}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 outline-none focus:border-cyan-500"
            >
              <option value="">Select agent</option>
              {(agentsQuery.data ?? []).map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name}
                </option>
              ))}
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Starting Balance ($)
            </span>
            <input
              type="number"
              min={10}
              step={100}
              value={startingBalance}
              onChange={(e) => setStartingBalance(Number(e.target.value) || 500)}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 outline-none focus:border-cyan-500"
            />
          </label>

          <label className="block space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Risk / Trade (%)
            </span>
            <select
              value={riskPctInput}
              onChange={(e) => setRiskPctInput(Number(e.target.value))}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 outline-none focus:border-cyan-500"
            >
              <option value={0.5}>0.5% (Conservative)</option>
              <option value={1.0}>1.0% (Standard)</option>
              <option value={2.0}>2.0% (Growth)</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Stop / Target (R:R)
            </span>
            <select
              value={`${atrStopMult}-${rrMultiple}`}
              onChange={(e) => {
                const [a, r] = e.target.value.split("-").map(Number);
                if (a) setAtrStopMult(a);
                if (r) setRrMultiple(r);
              }}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 outline-none focus:border-cyan-500"
            >
              <option value="1.5-1.5">1.5x ATR · 1.5R</option>
              <option value="1.5-2">1.5x ATR · 2.0R (Live)</option>
              <option value="1.5-2.5">1.5x ATR · 2.5R</option>
              <option value="2-2">2.0x ATR · 2.0R</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              History Bars
            </span>
            <select
              value={candleLimit}
              onChange={(e) => setCandleLimit(Number(e.target.value))}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 outline-none focus:border-cyan-500"
            >
              <option value={500}>500 bars (~5d on 15m)</option>
              <option value={1500}>1,500 bars (~15d on 15m)</option>
              <option value={3000}>3,000 bars (~30d on 15m)</option>
            </select>
          </label>

          <label className="block space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Session Window
            </span>
            <select
              value={sessionFilter}
              onChange={(e) => setSessionFilter(e.target.value as "london_ny" | "all")}
              className="w-full rounded-xl border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 outline-none focus:border-cyan-500"
            >
              <option value="london_ny">London + NY (07–20 UTC)</option>
              <option value="all">24h All Sessions</option>
            </select>
          </label>

          <div className="space-y-1">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 block">
              +1R Breakeven Move
            </span>
            <button
              type="button"
              onClick={() => setBreakevenAt1R((v) => !v)}
              className={`w-full rounded-xl border px-3 py-2 text-xs font-bold transition-colors ${
                breakevenAt1R
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                  : "border-slate-700 bg-slate-950 text-slate-400"
              }`}
            >
              {breakevenAt1R ? "ON (Matches Live)" : "OFF (Let Bracket Run)"}
            </button>
          </div>
        </div>

        {/* Recent Saved Runs Switcher */}
        {recentBacktestsQuery.data && recentBacktestsQuery.data.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-800/60 pt-3 text-[11px]">
            <span className="text-slate-500 font-semibold">Recent runs:</span>
            {recentBacktestsQuery.data.slice(0, 5).map((run) => {
              const active = latestBacktest?.id === run.id;
              return (
                <button
                  key={run.id}
                  type="button"
                  onClick={() => setLatestBacktest(run)}
                  className={`rounded-lg border px-2.5 py-1 font-mono transition-colors ${
                    active
                      ? "border-cyan-500/50 bg-cyan-500/15 text-cyan-200"
                      : "border-slate-800 bg-slate-900/60 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {run.symbol} {run.timeframe} ·{" "}
                  <span className={run.metrics.totalProfit >= 0 ? "text-emerald-400" : "text-rose-400"}>
                    {run.metrics.totalReturnPct >= 0 ? "+" : ""}
                    {run.metrics.totalReturnPct.toFixed(1)}%
                  </span>
                </button>
              );
            })}
          </div>
        )}

        {runBacktestMutation.error && (
          <div className="mt-4 rounded-2xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-200">
            {(runBacktestMutation.error as Error).message}
          </div>
        )}
        {screenerMutation.error && (
          <div className="mt-4 rounded-2xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-200">
            {(screenerMutation.error as Error).message}
          </div>
        )}
      </section>

      {/* 1B. MULTI-PAIR × 4-PLAYBOOK OUT-OF-SAMPLE EDGE FINDER LEADERBOARD */}
      {screenerResult && (
        <section className="rounded-3xl border border-cyan-500/30 bg-slate-950/90 p-5 backdrop-blur space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 pb-3">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <Compass className="h-4 w-4 text-cyan-400" />
                <h3 className="text-sm font-bold text-slate-100">
                  Out-of-Sample Edge Leaderboard ({screenerResult.symbolsScanned} Pairs × 4 Playbooks · {screenerResult.timeframe})
                </h3>
                <span className="rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-bold text-emerald-300">
                  {screenerResult.passCount} PASS
                </span>
                <span className="rounded-full border border-amber-500/30 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-bold text-amber-300">
                  {screenerResult.marginalCount} MARGINAL
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-400">
                Ranked strictly on the <strong>locked final 40% unseen out-of-sample slice</strong> (prevents overfitting). Only pairs profitable in BOTH full history and unseen OOS earn a PASS.
              </p>
            </div>

            {screenerResult.recommendedPairs.length > 0 && (
              <button
                type="button"
                disabled={promoteMutation.isPending}
                onClick={() =>
                  promoteMutation.mutate({
                    symbols: screenerResult.recommendedPairs,
                    playbook: screenerResult.leaderboard[0]?.playbookId,
                  })
                }
                className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-emerald-400 to-cyan-400 px-4 py-2 text-xs font-bold text-slate-950 shadow hover:from-emerald-300 hover:to-cyan-300 disabled:opacity-50"
              >
                <Rocket className="h-3.5 w-3.5" />
                {promoteMutation.isPending
                  ? "Promoting..."
                  : `Promote ${screenerResult.recommendedPairs.length} PASS Pair(s) to Auto-Bot`}
              </button>
            )}
          </div>

          {promoteFeedback && (
            <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
              {promoteFeedback}
            </div>
          )}

          <div className="w-full overflow-hidden rounded-xl border border-slate-800/70">
            <table className="w-full table-fixed text-left text-xs">
              <thead className="bg-slate-900/70 text-[10px] uppercase tracking-wider text-slate-400 border-b border-slate-800/70">
                <tr>
                  <th className="w-[26%] px-3 py-2.5 font-medium">Pair &amp; Playbook</th>
                  <th className="w-[14%] px-3 py-2.5 font-medium text-center">Verdict</th>
                  <th className="w-[22%] px-3 py-2.5 font-medium text-right">Unseen OOS (40%)</th>
                  <th className="w-[22%] px-3 py-2.5 font-medium text-right">Full Window</th>
                  <th className="w-[16%] px-3 py-2.5 font-medium text-center">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/50">
                {screenerResult.leaderboard.slice(0, 12).map((row) => (
                  <tr
                    key={`${row.symbol}-${row.playbookId}`}
                    className="hover:bg-slate-900/50 transition-colors"
                  >
                    <td className="px-3 py-2.5">
                      <p className="font-bold text-slate-100">{row.symbol}</p>
                      <p className="text-[10px] text-cyan-300 truncate">{row.playbookName}</p>
                    </td>
                    <td className="px-3 py-2.5 text-center">
                      <span
                        className={`inline-block rounded-full px-2 py-0.5 text-[10px] font-black uppercase ${
                          row.verdict === "PASS"
                            ? "border border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : row.verdict === "MARGINAL"
                              ? "border border-amber-500/40 bg-amber-500/15 text-amber-300"
                              : "border border-slate-700 bg-slate-800/70 text-slate-400"
                        }`}
                      >
                        {row.verdict}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono">
                      <p
                        className={`font-bold ${
                          row.outOfSample.netProfit > 0
                            ? "text-emerald-400"
                            : row.outOfSample.netProfit < 0
                              ? "text-rose-400"
                              : "text-slate-400"
                        }`}
                      >
                        {formatMoney(row.outOfSample.netProfit)} · PF {row.outOfSample.profitFactor.toFixed(2)}
                      </p>
                      <p className="text-[10px] text-slate-500">
                        {row.outOfSample.totalTrades} trades · {row.outOfSample.winRatePct.toFixed(0)}% WR
                      </p>
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono">
                      <p
                        className={
                          row.full.netProfit > 0
                            ? "text-emerald-300"
                            : row.full.netProfit < 0
                              ? "text-rose-300"
                              : "text-slate-400"
                        }
                      >
                        {formatMoney(row.full.netProfit)} · PF {row.full.profitFactor.toFixed(2)}
                      </p>
                      <p className="text-[10px] text-slate-500">
                        {row.full.totalTrades} trades · DD {row.full.maxDrawdownPct.toFixed(1)}%
                      </p>
                    </td>
                    <td className="px-3 py-2.5 text-center">
                      <button
                        type="button"
                        onClick={() => setSymbol(row.symbol)}
                        className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-[10px] font-semibold text-cyan-200 hover:bg-cyan-500/20"
                      >
                        Inspect Pair
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {screenerResult.passCount === 0 && (
            <p className="text-xs text-amber-300">
              No pair passed strict out-of-sample gates on {screenerResult.timeframe} ({screenerResult.barsRequested} bars). Try switching timeframe to <strong>1h</strong>, toggling <strong>+1R Breakeven OFF</strong>, or increasing History Bars to <strong>3,000</strong>.
            </p>
          )}
        </section>
      )}

      {/* 2. EMPTY STATE BEFORE FIRST RUN */}
      {!latestBacktest && !runBacktestMutation.isPending && (
      {!latestBacktest && !screenerResult && !runBacktestMutation.isPending && (
        <section className="rounded-3xl border border-dashed border-slate-800 bg-slate-950/60 p-8 text-center">
          <FlaskConical className="mx-auto h-9 w-9 text-cyan-400/70" />
          <h3 className="mt-3 text-base font-bold text-slate-100">
            Ready to test {symbol} ({timeframe})
          </h3>
          <p className="mx-auto mt-1.5 max-w-xl text-xs leading-relaxed text-slate-400">
            Set your real starting balance (e.g. <strong>$500</strong>), pick <strong>1,500 bars</strong> for enough sample trades, and click <strong>Run Backtest</strong>. You will get a plain-English <strong>PASS / MARGINAL / FAIL</strong> verdict, an Equity Curve, and a breakdown of which setup triggers actually made money.
          </p>
        </section>
      )}

      {/* 3. INSTANT VERDICT BANNER + 5 CORE METRICS */}
      {latestBacktest && metrics && verdict && (
        <>
          <section
            className={`rounded-3xl border p-5 backdrop-blur ${
              verdict.level === "pass"
                ? "border-emerald-500/40 bg-emerald-950/20"
                : verdict.level === "marginal"
                  ? "border-amber-500/40 bg-amber-950/20"
                  : "border-rose-500/40 bg-rose-950/20"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex items-start gap-3">
                {verdict.level === "pass" ? (
                  <CheckCircle2 className="mt-0.5 h-6 w-6 shrink-0 text-emerald-400" />
                ) : verdict.level === "marginal" ? (
                  <AlertTriangle className="mt-0.5 h-6 w-6 shrink-0 text-amber-400" />
                ) : (
                  <ShieldAlert className="mt-0.5 h-6 w-6 shrink-0 text-rose-400" />
                )}
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`rounded-full px-2.5 py-0.5 text-[10px] font-black uppercase tracking-wider ${
                        verdict.level === "pass"
                          ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                          : verdict.level === "marginal"
                            ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                            : "bg-rose-500/20 text-rose-300 border border-rose-500/40"
                      }`}
                    >
                      {verdict.badge}
                    </span>
                    <span className="text-xs font-mono text-slate-300">
                      {runSymbol} · {latestBacktest.timeframe} · {latestBacktest.validation.candlesChecked} bars
                    </span>
                    {latestBacktest.validation.dataSource && (
                      <span className="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] uppercase font-mono text-slate-300">
                        Data: {latestBacktest.validation.dataSource}
                      </span>
                    )}
                    {diagnostics.parityMode && (
                      <span className="rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[10px] font-semibold text-cyan-300">
                        {diagnostics.parityMode === "mtf_h4_h1_m15" ? "Live MTF H4+H1+M15 Parity" : "Single-TF Proxy"}
                      </span>
                    )}
                  </div>
                  <h3 className="mt-1.5 text-base font-bold text-slate-100">{verdict.headline}</h3>
                  <p className="mt-0.5 text-xs text-slate-300">{verdict.detail}</p>
                </div>
              </div>

              <div className="text-right font-mono">
                <p className="text-[10px] uppercase tracking-wider text-slate-400">Simulated Balance</p>
                <p className="text-lg font-black text-slate-100">
                  ${runStartingBalance.toLocaleString()} →{" "}
                  <span className={metrics.totalProfit >= 0 ? "text-emerald-400" : "text-rose-400"}>
                    ${metrics.endingBalance.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </span>
                </p>
                <p className={`text-xs font-semibold ${metrics.totalProfit >= 0 ? "text-emerald-300" : "text-rose-300"}`}>
                  {formatMoney(metrics.totalProfit)} ({metrics.totalReturnPct >= 0 ? "+" : ""}
                  {metrics.totalReturnPct.toFixed(2)}%)
                </p>
              </div>
            </div>
          </section>

          {/* 5 ESSENTIAL METRICS (PLAIN LABELS + TARGETS) */}
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            <CompactKpi
              label="Profit Factor"
              value={metrics.profitFactor.toFixed(2)}
              hint="Target ≥ 1.25 (wins ÷ losses)"
              tone={metrics.profitFactor >= 1.25 ? "positive" : metrics.profitFactor >= 1 ? "neutral" : "negative"}
            />
            <CompactKpi
              label="Win Rate"
              value={`${metrics.winRate.toFixed(1)}%`}
              hint={`${metrics.totalTrades} closed trades (BE: ${breakevenWinRatePct}%)`}
              tone={metrics.winRate >= Number(breakevenWinRatePct) ? "positive" : "negative"}
            />
            <CompactKpi
              label="Avg Profit / Trade"
              value={formatMoney(metrics.expectancy)}
              hint="Net expectancy after spread & fees"
              tone={metrics.expectancy > 0 ? "positive" : metrics.expectancy < 0 ? "negative" : "neutral"}
            />
            <CompactKpi
              label="Max Drawdown"
              value={`${metrics.maxDrawdownPct.toFixed(2)}%`}
              hint="Worst peak-to-valley dip"
              tone={metrics.maxDrawdownPct <= 10 ? "positive" : "negative"}
            />
            <CompactKpi
              label="Sharpe Ratio"
              value={metrics.sharpeRatio.toFixed(2)}
              hint={`In market ${metrics.exposureTimePct.toFixed(0)}% of bars`}
              tone={metrics.sharpeRatio >= 1 ? "positive" : "neutral"}
            />
          </div>

          {/* 4. CLEAN TABBED WORKSPACE */}
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-800/80 pb-2">
            {(
              [
                { id: "overview", label: "Overview & Equity Curve" },
                { id: "replay", label: `Chart & Trades (${latestBacktest.trades.length})` },
                { id: "stress", label: "Walk-Forward & Stress Tests" },
                { id: "ai", label: "AI Operator Brief" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`rounded-xl px-4 py-2 text-xs font-bold transition-all ${
                  activeTab === tab.id
                    ? "border border-cyan-500/40 bg-cyan-500/15 text-cyan-200"
                    : "text-slate-400 hover:bg-slate-900/60 hover:text-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {/* TAB 1: OVERVIEW & EQUITY */}
          {activeTab === "overview" && (
            <div className="grid gap-5 xl:grid-cols-[1.25fr_0.75fr]">
              <div className="min-w-0 space-y-5">
                {/* Equity Curve Chart */}
                <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                  <div className="flex items-center justify-between border-b border-slate-800/80 pb-3 mb-4">
                    <div className="flex items-center gap-2">
                      {metrics.totalProfit >= 0 ? (
                        <TrendingUp className="h-4 w-4 text-emerald-400" />
                      ) : (
                        <TrendingDown className="h-4 w-4 text-rose-400" />
                      )}
                      <h3 className="text-sm font-bold text-slate-100">Account Equity Curve</h3>
                    </div>
                    <span className="text-xs font-mono text-slate-400">
                      Start ${runStartingBalance.toLocaleString()} · End ${metrics.endingBalance.toFixed(2)}
                    </span>
                  </div>
                  <EquityCurveChart
                    points={latestBacktest.equityCurve}
                    startingBalance={runStartingBalance}
                  />
                </section>

                {/* Trigger Breakdown */}
                <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                  <div className="flex items-center justify-between border-b border-slate-800/80 pb-3 mb-3">
                    <div className="flex items-center gap-2">
                      <Activity className="h-4 w-4 text-cyan-400" />
                      <h3 className="text-sm font-bold text-slate-100">
                        Performance by Setup Trigger (Keep Winners, Kill Losers)
                      </h3>
                    </div>
                  </div>
                  {triggerEntries.length > 0 ? (
                    <div className="grid gap-3 sm:grid-cols-3">
                      {triggerEntries.map(([name, row]) => (
                        <div
                          key={name}
                          className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5"
                        >
                          <p className="text-xs font-bold uppercase tracking-wide text-cyan-300">
                            {name.replaceAll("_", " ")}
                          </p>
                          <p
                            className={`mt-1.5 font-mono text-lg font-black ${
                              row.netProfit >= 0 ? "text-emerald-400" : "text-rose-400"
                            }`}
                          >
                            {formatMoney(row.netProfit)}
                          </p>
                          <p className="mt-1 text-[11px] text-slate-400">
                            {row.trades} trades · {row.wins} wins ({row.winRatePct.toFixed(0)}% WR)
                          </p>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="text-xs text-slate-400">
                      No closed trades with trigger breakdown in this window yet. Try increasing History Bars to 1,500 or 3,000.
                    </p>
                  )}
                </section>
              </div>

              {/* Right Column: Plain Takeaways + Excursion / Monte Carlo */}
              <div className="min-w-0 space-y-5">
                <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                  <h3 className="text-sm font-bold text-slate-100 border-b border-slate-800/80 pb-3">
                    What This Run Means (Plain English)
                  </h3>
                  <div className="mt-3 space-y-2.5">
                    {takeaways.map((line) => (
                      <div
                        key={line}
                        className="rounded-xl border border-slate-800/80 bg-slate-900/50 p-3 text-xs leading-relaxed text-slate-200"
                      >
                        {line}
                      </div>
                    ))}
                  </div>
                  {latestBacktest.validation.warnings.length > 0 && (
                    <div className="mt-3 space-y-1 rounded-xl border border-amber-500/25 bg-amber-500/10 p-3 text-[11px] text-amber-100">
                      <p className="font-bold uppercase tracking-wider text-amber-300">Engine Notes</p>
                      {latestBacktest.validation.warnings.map((w) => (
                        <p key={w}>• {w}</p>
                      ))}
                    </div>
                  )}
                </section>

                {/* Excursion & Monte Carlo Summary */}
                <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5 space-y-3">
                  <h3 className="text-sm font-bold text-slate-100 border-b border-slate-800/80 pb-2.5">
                    Robustness Check (Excursion &amp; Monte Carlo)
                  </h3>
                  <div className="grid grid-cols-2 gap-3 text-xs">
                    <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-3">
                      <p className="text-[10px] uppercase text-slate-400">Monte Carlo Win Prob</p>
                      <p className="mt-1 font-mono text-base font-bold text-slate-100">
                        {diagnostics.monteCarlo?.available
                          ? `${diagnostics.monteCarlo.probProfitable}%`
                          : "Need 5+ trades"}
                      </p>
                      <p className="mt-0.5 text-[10px] text-slate-500">
                        {diagnostics.monteCarlo?.available
                          ? `5th-pct worst: ${formatMoney(diagnostics.monteCarlo.p5Profit ?? 0)}`
                          : "Resamples trade order"}
                      </p>
                    </div>
                    <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-3">
                      <p className="text-[10px] uppercase text-slate-400">Avg MFE / MAE (R)</p>
                      <p className="mt-1 font-mono text-base font-bold text-slate-100">
                        {diagnostics.excursion?.count
                          ? `+${diagnostics.excursion.avgMfeR}R / ${diagnostics.excursion.avgMaeR}R`
                          : "—"}
                      </p>
                      <p className="mt-0.5 text-[10px] text-slate-500">
                        {diagnostics.excursion?.count
                          ? `${diagnostics.excursion.losersThatReachedPlus1R} losers hit +1R first`
                          : "Max favorable vs adverse"}
                      </p>
                    </div>
                  </div>
                </section>
              </div>
            </div>
          )}

          {/* TAB 2: CHART & REPLAY + EXECUTION LOG */}
          {activeTab === "replay" && (
            <div className="grid gap-5 xl:grid-cols-[1.2fr_0.8fr]">
              <div className="min-w-0 space-y-4">
                {chartData.length > 0 && (
                  <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => setIsPlaying((c) => !c)}
                          className="rounded-xl border border-cyan-500/30 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-200"
                        >
                          {isPlaying ? "Pause Replay" : "Play Replay"}
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setIsPlaying(false);
                            setPlaybackIndex(0);
                          }}
                          className="rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200"
                        >
                          Restart
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setIsPlaying(false);
                            setPlaybackIndex(Math.max(0, playbackIndex - 1));
                          }}
                          className="rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200"
                        >
                          Step Back
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setIsPlaying(false);
                            setPlaybackIndex(Math.min(chartData.length - 1, playbackIndex + 1));
                          }}
                          className="rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200"
                        >
                          Step Forward
                        </button>
                      </div>
                      <button
                        type="button"
                        disabled={!playbackTime}
                        onClick={() =>
                          submitBacktestQuestion({
                            message: buildReplayMomentPrompt(playbackTime, playbackIndex, playedTrades.length),
                            replayTime: playbackTime,
                            playbackIndex,
                          })
                        }
                        className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-semibold text-amber-200 disabled:opacity-40"
                      >
                        Explain Current Replay Moment
                      </button>
                    </div>

                    <div className="mt-3">
                      <input
                        aria-label="Replay progress"
                        type="range"
                        min={0}
                        max={Math.max(0, chartData.length - 1)}
                        value={Math.min(playbackIndex, Math.max(0, chartData.length - 1))}
                        onChange={(event) => {
                          setIsPlaying(false);
                          setPlaybackIndex(Number(event.target.value));
                        }}
                        className="h-2 w-full cursor-pointer appearance-none rounded-full bg-slate-800 accent-emerald-300"
                      />
                      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                        <span>
                          Replay bar {Math.min(playbackIndex + 1, chartData.length)} of {chartData.length}
                        </span>
                        <span>{playbackTime ? new Date(playbackTime).toLocaleString() : "—"}</span>
                        <span>{playedTrades.length} trade events revealed</span>
                      </div>
                    </div>
                  </section>
                )}

                <CandlestickChart
                  data={chartData}
                  trades={latestBacktest.trades}
                  playbackIndex={playbackIndex}
                  selectedTradeId={selectedReplayTrade?.id ?? undefined}
                  onTradeSelect={(trade) => {
                    setSelectedReplayTradeId(trade.id);
                    setBacktestMessage(buildTradePrompt(trade, runSymbol));
                  }}
                />
              </div>

              {/* Execution Log with Proper FX Precision */}
              <div className="min-w-0 space-y-4">
                <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-4">
                  <div className="flex items-center justify-between border-b border-slate-800/80 pb-3">
                    <h3 className="text-sm font-bold text-slate-100">Simulated Trade Log</h3>
                    <span className="text-[11px] font-mono text-slate-400">
                      Showing latest {Math.min(20, playedTrades.length)} of {playedTrades.length}
                    </span>
                  </div>

                  <div className="mt-3 max-h-[460px] space-y-2.5 overflow-y-auto pr-1">
                    {playedTrades
                      .slice(-20)
                      .reverse()
                      .map((trade) => {
                        const isExit = trade.profit !== undefined && trade.profit !== null;
                        const isWin = (trade.profit ?? 0) > 0;
                        return (
                          <div
                            key={trade.id}
                            className={`rounded-xl border p-3 text-xs ${
                              selectedReplayTrade?.id === trade.id
                                ? "border-amber-400/50 bg-amber-500/10"
                                : "border-slate-800 bg-slate-900/50"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex items-center gap-2">
                                <span
                                  className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${
                                    trade.type === "buy"
                                      ? "bg-emerald-500/15 text-emerald-300"
                                      : "bg-rose-500/15 text-rose-300"
                                  }`}
                                >
                                  {trade.type.toUpperCase()}
                                </span>
                                <span className="font-mono font-semibold text-slate-100">
                                  {formatAssetPrice(trade.price, runSymbol)}
                                </span>
                              </div>
                              {isExit ? (
                                <span
                                  className={`font-mono font-bold ${
                                    isWin ? "text-emerald-400" : "text-rose-400"
                                  }`}
                                >
                                  {formatMoney(trade.profit ?? 0)}
                                </span>
                              ) : (
                                <span className="text-[10px] uppercase text-slate-500">Entry</span>
                              )}
                            </div>
                            <p className="mt-1 text-[10px] text-slate-500">
                              {new Date(trade.time).toLocaleString()}
                            </p>
                            <p className="mt-1 text-[11px] text-slate-400 break-words">{trade.reason}</p>
                            <div className="mt-2 flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => {
                                  setSelectedReplayTradeId(trade.id);
                                  submitBacktestQuestion({
                                    message: buildTradePrompt(trade, runSymbol),
                                    tradeId: trade.id,
                                    replayTime: playbackTime,
                                    playbackIndex,
                                  });
                                }}
                                className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-[10px] font-semibold text-cyan-200 hover:bg-cyan-500/20"
                              >
                                Explain This Trade
                              </button>
                            </div>
                          </div>
                        );
                      })}

                    {playedTrades.length === 0 && (
                      <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-4 text-center text-xs text-slate-500">
                        No trades triggered in this replay window.
                      </div>
                    )}
                  </div>
                </section>
              </div>
            </div>
          )}

          {/* TAB 3: WALK-FORWARD, SENSITIVITY & EXPLORATORY ML */}
          {activeTab === "stress" && (
            <div className="space-y-5">
              <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 pb-3">
                  <div>
                    <h3 className="text-sm font-bold text-slate-100">Walk-Forward Out-of-Sample Check</h3>
                    <p className="text-xs text-slate-400">
                      Splits history into rolling unseen slices to verify performance isn&apos;t just lucky timing on one stretch.
                    </p>
                  </div>
                  {walkForward && (
                    <span className="rounded-xl border border-slate-700 bg-slate-900 px-3 py-1 text-xs font-bold text-slate-200">
                      {formatWalkForwardVerdict(walkForward.verdict)}
                    </span>
                  )}
                </div>

                {walkForward?.available ? (
                  <>
                    <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                      <CompactKpi
                        label="Test Windows"
                        value={`${walkForward.windowCount}`}
                        hint={`${walkForward.testCandlesPerWindow} unseen bars each`}
                        tone="neutral"
                      />
                      <CompactKpi
                        label="Avg Test Return"
                        value={`${walkForward.averageTestReturnPct.toFixed(2)}%`}
                        hint={`Profitable windows: ${walkForward.profitableWindowPct.toFixed(0)}%`}
                        tone={walkForward.averageTestReturnPct >= 0 ? "positive" : "negative"}
                      />
                      <CompactKpi
                        label="Avg Test Sharpe"
                        value={walkForward.averageTestSharpeRatio.toFixed(2)}
                        hint={`Avg drawdown ${walkForward.averageTestDrawdownPct.toFixed(2)}%`}
                        tone={walkForward.averageTestSharpeRatio >= 0.8 ? "positive" : "neutral"}
                      />
                      <CompactKpi
                        label="Benchmark Beat Rate"
                        value={`${walkForward.benchmarkBeatRatePct.toFixed(0)}%`}
                        hint="Relevant mainly for Crypto/Stocks"
                        tone="neutral"
                      />
                    </div>

                    <div className="mt-4 grid gap-3 md:grid-cols-3">
                      {walkForward.windows.map((win) => (
                        <div
                          key={win.index}
                          className="rounded-xl border border-slate-800 bg-slate-900/50 p-3.5 text-xs"
                        >
                          <div className="flex items-center justify-between">
                            <span className="font-bold text-slate-100">Window {win.index}</span>
                            <span
                              className={`font-mono font-bold ${
                                win.testReturnPct >= 0 ? "text-emerald-400" : "text-rose-400"
                              }`}
                            >
                              {win.testReturnPct >= 0 ? "+" : ""}
                              {win.testReturnPct.toFixed(2)}%
                            </span>
                          </div>
                          <p className="mt-1 text-[10px] text-slate-500">
                            Test: {new Date(win.testStart).toLocaleDateString()} →{" "}
                            {new Date(win.testEnd).toLocaleDateString()}
                          </p>
                          <p className="mt-1.5 text-slate-400">
                            Trades: {win.testTotalTrades} · DD: {win.testMaxDrawdownPct.toFixed(2)}% · Sharpe:{" "}
                            {win.testSharpeRatio.toFixed(2)}
                          </p>
                        </div>
                      ))}
                    </div>
                  </>
                ) : (
                  <p className="mt-3 text-xs text-slate-400">
                    {walkForward?.warnings[0] ?? "Use at least 500+ bars to unlock walk-forward windows."}
                  </p>
                )}
              </section>

              {/* Sensitivity Grid */}
              {diagnostics.sensitivity?.available && diagnostics.sensitivity.rows && (
                <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                  <h3 className="text-sm font-bold text-slate-100">
                    Parameter Sensitivity (ATR Stop × R:R Target)
                  </h3>
                  <p className="mt-0.5 text-xs text-slate-400">
                    A healthy strategy stays profitable across neighboring stop/target combos instead of collapsing if one parameter shifts.
                  </p>
                  <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                    {diagnostics.sensitivity.rows.map((row) => (
                      <div
                        key={`${row.atrStopMultiplier}-${row.rewardRiskMultiple}`}
                        className="rounded-xl border border-slate-800 bg-slate-900/50 p-3 text-xs"
                      >
                        <p className="font-mono font-bold text-cyan-300">
                          {row.atrStopMultiplier}x ATR · {row.rewardRiskMultiple}R
                        </p>
                        <p
                          className={`mt-1 font-mono text-base font-bold ${
                            (row.totalReturnPct ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {(row.totalReturnPct ?? 0) >= 0 ? "+" : ""}
                          {(row.totalReturnPct ?? 0).toFixed(2)}%
                        </p>
                        <p className="mt-0.5 text-[11px] text-slate-400">
                          PF {(row.profitFactor ?? 0).toFixed(2)} · {row.totalTrades ?? 0} trades · DD{" "}
                          {(row.maxDrawdownPct ?? 0).toFixed(1)}%
                        </p>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Exploratory ML Model (Collapsed by default so it never confuses strategy results) */}
              {modelAnalysis?.available && (
                <details className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-4 text-xs">
                  <summary className="cursor-pointer font-bold text-slate-300 hover:text-cyan-300">
                    Exploratory Baseline ML Model (Diagnostic Only — Not Used for Trade Execution)
                  </summary>
                  <div className="mt-3 space-y-3 text-slate-300">
                    <p>{modelAnalysis.explanation.summary}</p>
                    <div className="grid gap-3 sm:grid-cols-4">
                      <CompactKpi
                        label="Model Lean"
                        value={modelAnalysis.signal.action.toUpperCase()}
                        hint={`${modelAnalysis.signal.probabilityUpPct.toFixed(1)}% upside`}
                        tone="neutral"
                      />
                      <CompactKpi
                        label="Held-Out Accuracy"
                        value={`${modelAnalysis.performance.testAccuracyPct.toFixed(1)}%`}
                        hint={`Train ${modelAnalysis.performance.trainAccuracyPct.toFixed(1)}%`}
                        tone={modelAnalysis.performance.testAccuracyPct >= 55 ? "positive" : "negative"}
                      />
                      <CompactKpi
                        label="Long Hit Rate"
                        value={`${modelAnalysis.performance.predictedLongHitRatePct.toFixed(1)}%`}
                        hint={`${modelAnalysis.testSamples} locked test samples`}
                        tone="neutral"
                      />
                      <CompactKpi
                        label="Horizon"
                        value={`${modelAnalysis.labelHorizonBars} bars`}
                        hint="Triple-barrier logistic baseline"
                        tone="neutral"
                      />
                    </div>
                  </div>
                </details>
              )}
            </div>
          )}

          {/* TAB 4: AI OPERATOR BRIEF */}
          {activeTab === "ai" && (
            <div className="grid gap-5 xl:grid-cols-[0.9fr_1.1fr]">
              <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-cyan-400" />
                  <h3 className="text-sm font-bold text-slate-100">Ask TradeFlow AI About This Run</h3>
                </div>
                <p className="mt-1 text-xs text-slate-400">
                  The AI reads this exact backtest, walk-forward result, and any trade you clicked in Replay.
                </p>
                <textarea
                  value={backtestMessage}
                  onChange={(e) => setBacktestMessage(e.target.value)}
                  className="mt-3 min-h-28 w-full rounded-2xl border border-slate-700 bg-slate-900 px-3.5 py-2.5 text-xs text-slate-100 outline-none focus:border-cyan-500"
                />
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={backtestChatMutation.isPending}
                    onClick={() => submitBacktestQuestion({ message: backtestMessage })}
                    className="rounded-xl bg-cyan-400 px-4 py-2 text-xs font-bold text-slate-950 hover:bg-cyan-300 disabled:opacity-50"
                  >
                    {backtestChatMutation.isPending ? "Analyzing..." : "Generate Brief"}
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      submitBacktestQuestion({
                        message: "What single parameter or pair filter would improve this strategy most?",
                      })
                    }
                    className="rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-200 hover:border-cyan-500/40"
                  >
                    Suggest Next Test
                  </button>
                </div>
                {backtestChatMutation.error && (
                  <p className="mt-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
                    {(backtestChatMutation.error as Error).message}
                  </p>
                )}
              </section>

              <section className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-5">
                <div className="flex items-center gap-2 border-b border-slate-800/80 pb-2.5">
                  <Bot className="h-4 w-4 text-cyan-400" />
                  <h3 className="text-sm font-bold text-slate-100">Operator Conversation</h3>
                </div>
                <div className="mt-3 max-h-[380px] space-y-3 overflow-y-auto pr-1">
                  {(backtestChatMutation.data?.messages ?? []).filter((m) => m.role !== "tool").length > 0 ? (
                    (backtestChatMutation.data?.messages ?? [])
                      .filter((m) => m.role !== "tool")
                      .map((entry) => (
                        <div
                          key={entry.id}
                          className={`rounded-xl border p-3.5 text-xs ${
                            entry.role === "user"
                              ? "border-cyan-800/50 bg-cyan-950/30 text-cyan-100"
                              : "border-slate-800 bg-slate-900/70 text-slate-100"
                          }`}
                        >
                          <p className="mb-1 text-[10px] font-bold uppercase text-slate-400">
                            {entry.role === "user" ? "You" : "TradeFlow AI"}
                          </p>
                          {entry.role === "assistant" ? (
                            <MarkdownRenderer content={entry.content} />
                          ) : (
                            <p className="whitespace-pre-wrap">{entry.content}</p>
                          )}
                        </div>
                      ))
                  ) : (
                    <p className="rounded-xl border border-dashed border-slate-800 p-5 text-center text-xs text-slate-500">
                      Click <strong>Generate Brief</strong> to get a plain-English diagnosis of this run.
                    </p>
                  )}
                </div>
              </section>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function CompactKpi({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: string;
  hint: string;
  tone?: "positive" | "negative" | "neutral";
}) {
  const color =
    tone === "positive"
      ? "text-emerald-400"
      : tone === "negative"
        ? "text-rose-400"
        : "text-slate-100";
  return (
    <div className="rounded-2xl border border-slate-800/80 bg-slate-950/80 p-4">
      <p className="text-[10px] font-bold uppercase tracking-wider text-slate-400">{label}</p>
      <p className={`mt-1 font-mono text-2xl font-black ${color}`}>{value}</p>
      <p className="mt-1 text-[11px] text-slate-500">{hint}</p>
    </div>
  );
}

function EquityCurveChart({
  points,
  startingBalance,
}: {
  points: EquityPoint[];
  startingBalance: number;
}) {
  if (!points || points.length < 2) {
    return (
      <div className="flex h-44 items-center justify-center rounded-xl border border-dashed border-slate-800 text-xs text-slate-500">
        No equity curve points recorded for this run.
      </div>
    );
  }

  const values = points.map((p) => p.value);
  const minVal = Math.min(startingBalance, ...values);
  const maxVal = Math.max(startingBalance, ...values);
  const span = Math.max(maxVal - minVal, startingBalance * 0.01 || 1);
  const padY = span * 0.1;
  const lo = minVal - padY;
  const hi = maxVal + padY;

  const width = 760;
  const height = 190;
  const toX = (i: number) => (i / Math.max(1, points.length - 1)) * width;
  const toY = (v: number) => height - ((v - lo) / (hi - lo)) * height;

  const polyline = points.map((p, i) => `${toX(i).toFixed(1)},${toY(p.value).toFixed(1)}`).join(" ");
  const baselineY = toY(startingBalance);
  const isUp = (points[points.length - 1]?.value ?? startingBalance) >= startingBalance;
  const stroke = isUp ? "#34d399" : "#fb7185";

  return (
    <div className="w-full overflow-hidden">
      <svg viewBox={`0 0 ${width} ${height}`} className="h-48 w-full">
        <line
          x1={0}
          x2={width}
          y1={baselineY}
          y2={baselineY}
          stroke="#475569"
          strokeDasharray="5 5"
          strokeWidth={1.2}
        />
        <polyline fill="none" stroke={stroke} strokeWidth={2.2} points={polyline} />
      </svg>
      <div className="mt-1.5 flex items-center justify-between text-[10px] font-mono text-slate-500">
        <span>{new Date(points[0]!.time).toLocaleDateString()}</span>
        <span>Peak: ${maxVal.toFixed(2)} · Low: ${minVal.toFixed(2)}</span>
        <span>{new Date(points[points.length - 1]!.time).toLocaleDateString()}</span>
      </div>
    </div>
  );
}

function evaluateBacktestVerdict(metrics: BacktestMetrics, symbol: string) {
  if (metrics.totalTrades === 0) {
    return {
      level: "fail" as const,
      badge: "NO TRADES",
      headline: `No aligned setups fired on ${symbol} in this window.`,
      detail: "Increase History Bars to 1,500–3,000 or test a more directional pair (e.g. USD/JPY, NZD/USD, XAU/USD).",
    };
  }
  if (metrics.totalProfit > 0 && metrics.profitFactor >= 1.25 && metrics.totalTrades >= 15 && metrics.maxDrawdownPct <= 15) {
    return {
      level: "pass" as const,
      badge: "PASS · READY FOR DEMO / CENT",
      headline: `Positive edge verified on ${symbol} (PF ${metrics.profitFactor.toFixed(2)} across ${metrics.totalTrades} trades).`,
      detail: `Each trade averaged ${formatMoney(metrics.expectancy)} after spread/fees with controlled ${metrics.maxDrawdownPct.toFixed(1)}% max drawdown.`,
    };
  }
  if (metrics.totalProfit > 0 && metrics.profitFactor >= 1.0) {
    return {
      level: "marginal" as const,
      badge: "EARLY / MARGINAL",
      headline:
        metrics.totalTrades < 15
          ? `Profitable so far, but only ${metrics.totalTrades} closed trades — too small a sample.`
          : `Slightly profitable (PF ${metrics.profitFactor.toFixed(2)}), but edge is thin.`,
      detail: "Test 3,000 bars and compare +1R Breakeven ON vs OFF before trusting this pair with real money.",
    };
  }
  return {
    level: "fail" as const,
    badge: "DO NOT TRADE YET",
    headline: `Strategy lost ${formatMoney(metrics.totalProfit)} on ${symbol} (PF ${metrics.profitFactor.toFixed(2)}).`,
    detail: "This pair/timeframe did not show positive expectancy here. Test another pair or toggle +1R Breakeven OFF to see if stops were clipped early.",
  };
}

function buildPlainTakeaways(
  metrics: BacktestMetrics,
  symbol: string,
  walkForward?: BacktestWalkForward,
  diagnostics?: DiagnosticsBag,
): string[] {
  const lines: string[] = [];
  const isFx = isForexSymbol(symbol);

  if (metrics.totalTrades < 15) {
    lines.push(
      `Sample size warning: only ${metrics.totalTrades} closed trades fired. Increase History Bars to 1,500–3,000 before drawing firm conclusions.`,
    );
  } else {
    lines.push(
      `Over ${metrics.totalTrades} trades, the strategy averaged ${formatMoney(metrics.expectancy)} per trade (Win Rate ${metrics.winRate.toFixed(1)}%, Profit Factor ${metrics.profitFactor.toFixed(2)}).`,
    );
  }

  if (!isFx) {
    if (metrics.excessReturnPct >= 0) {
      lines.push(
        `Beat buy-and-hold by +${metrics.excessReturnPct.toFixed(2)} percentage points while staying in the market only ${metrics.exposureTimePct.toFixed(0)}% of the time.`,
      );
    } else {
      lines.push(
        `Lagged passive buy-and-hold by ${Math.abs(metrics.excessReturnPct).toFixed(2)} percentage points (common when risking 1% per trade during a one-way crypto bull run).`,
      );
    }
  } else {
    lines.push(
      `Forex pairs are traded both LONG and SHORT with fixed % risk sizing, so judge this run by Profit Factor (≥ 1.25), Expectancy (> $0), and Max Drawdown rather than buy-and-hold.`,
    );
  }

  if (diagnostics?.excursion?.count && (diagnostics.excursion.losersThatReachedPlus1R ?? 0) > 0) {
    lines.push(
      `${diagnostics.excursion.losersThatReachedPlus1R} of ${diagnostics.excursion.count} trades reached +1R profit before turning into losses — A/B test +1R Breakeven ON vs OFF.`,
    );
  }

  if (walkForward?.available) {
    lines.push(
      `Walk-forward check across ${walkForward.windowCount} unseen windows: ${walkForward.profitableWindowPct.toFixed(0)}% profitable (avg ${walkForward.averageTestReturnPct >= 0 ? "+" : ""}${walkForward.averageTestReturnPct.toFixed(2)}%).`,
    );
  }

  return lines;
}

function buildReplayMomentPrompt(playbackTime?: string, playbackIndex?: number, revealedTrades = 0) {
  if (!playbackTime) {
    return "Explain this replay moment. What had the strategy seen so far, and what should I notice here?";
  }
  return `Explain this replay moment at ${new Date(playbackTime).toLocaleString()} on replay bar ${playbackIndex ?? 0}. What had the strategy seen so far, what was the latest revealed trade, and what should I notice here? ${revealedTrades} trade events were already visible.`;
}

function buildTradePrompt(trade: ExecutedTrade, symbol: string) {
  return `Explain this ${trade.type.toUpperCase()} trade on ${symbol} at ${new Date(trade.time).toLocaleString()} around ${formatAssetPrice(trade.price, symbol)}. Why did the strategy act here and what can we learn from the outcome?`;
}

function formatWalkForwardVerdict(verdict: string) {
  if (verdict === "pass") return "Out-of-sample pass";
  if (verdict === "mixed") return "Mixed evidence";
  if (verdict === "fail") return "Fails out-of-sample";
  if (verdict === "insufficient_data") return "More data needed";
  return "Unavailable";
}
