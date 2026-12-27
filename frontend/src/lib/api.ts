import type {
  AdminSession,
  AgentConfig,
  AiChatResponse,
  AISignalItem,
  BacktestRequest,
  BacktestResult,
  Candle,
  ForexPair,
  ForexQuote,
  PaperAccount,
  PaperOrder,
  RiskAssessment,
  RiskRules,
  SettingsResponse,
  TradeLogItem,
  TradingAccount,
  TradingPosition,
} from "../shared";

function resolveCandidateApiBases(): string[] {
  const envBase = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.trim().replace(/\/+$/, "");
  const isHttps = typeof window !== "undefined" && window.location.protocol === "https:";
  if (envBase && (isHttps || (!envBase.includes("localhost") && !envBase.includes("127.0.0.1")))) {
    return [envBase];
  }
  const host =
    typeof window !== "undefined" && window.location.hostname
      ? window.location.hostname
      : "localhost";
  const candidates = [
    ...(envBase ? [envBase] : []),
    `http://${host}:8000`,
    `http://${host}:4000`,
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:4000",
    "http://127.0.0.1:4000",
  ];
  return Array.from(new Set(candidates));
}

const CANDIDATE_API_BASES = resolveCandidateApiBases();
let activeApiBase = CANDIDATE_API_BASES[0];

async function extractErrorMessage(response: Response): Promise<string> {
  const body = await response.text();
  if (!body) {
    return `Request failed: ${response.status}`;
  }

  try {
    const payload = JSON.parse(body) as { detail?: string | string[] } | Record<string, unknown>;
    const detail = payload.detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (Array.isArray(detail) && typeof detail[0] === "string") {
      return detail[0];
    }
  } catch {
    const titleMatch = body.match(/<title>(.*?)<\/title>/i);
    const htmlError = titleMatch?.[1]?.replace(/\s+/g, " ").trim();
    if (htmlError) {
      return `Server error: ${htmlError}`;
    }
    return body;
  }

  return body;
}

async function fetchWithFallback(path: string, init: RequestInit): Promise<Response> {
  const orderedBases = [
    activeApiBase,
    ...CANDIDATE_API_BASES.filter((base) => base !== activeApiBase),
  ];
  let lastError: unknown;

  for (const base of orderedBases) {
    try {
      const headers = new Headers(init?.headers);
      if (!["GET", "HEAD", "OPTIONS"].includes(init?.method?.toUpperCase() ?? "GET")) {
        const token = await fetch(`${base}/api/v1/admin/csrf`, { credentials: "include", cache: "no-store" });
        if (!token.ok) throw new Error("Could not initialize a secure session");
        headers.set("X-CSRFToken", (await token.json()).csrfToken);
      }
      const response = await fetch(`${base}/api/v1${path}`, { ...init, headers });
      activeApiBase = base;
      return response;
    } catch (err) {
      // A lost response may follow an accepted order. Never replay mutations across ports.
      if (!["GET", "HEAD"].includes(init?.method?.toUpperCase() ?? "GET")) throw err;
      lastError = err;
    }
  }

  throw lastError instanceof Error
    ? lastError
    : new Error("Unable to connect to the TradeFlow backend API (checked ports 8000 and 4000).");
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetchWithFallback(path, {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(options?.headers ?? {}),
    },
    ...options,
  });

  if (!response.ok) {
    throw new Error(await extractErrorMessage(response));
  }

  return response.json() as Promise<T>;
}

export interface PositionDetailsResponse {
  success: boolean;
  symbol: string;
  display_symbol: string;
  asset_class: string;
  side: "long" | "short";
  qty: number;
  avg_entry_price: number;
  current_price: number;
  market_value: number;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
  breakeven_price: number;
  is_protected: boolean;
  risk_alert: string | null;
  active_protection: {
    trailing_stop: {
      id: string;
      trail_percent: number;
      trail_price: number;
      stop_price: number;
      hwm: number;
      qty: number;
    } | null;
    stop_loss: {
      id: string;
      stop_price: number;
      qty: number;
    } | null;
    take_profit: {
      id: string;
      limit_price: number;
      qty: number;
    } | null;
  };
  trailing_presets: {
    conservative_3pct: { pct: number; stop_price: number; guaranteed_pnl: number };
    balanced_5pct: { pct: number; stop_price: number; guaranteed_pnl: number };
    swing_8pct: { pct: number; stop_price: number; guaranteed_pnl: number };
  };
  error?: string;
}

export interface BrokerGatewayResponse {
  activeBroker: "alpaca" | "mt5";
  brokers: {
    alpaca: {
      name: string;
      mode: string;
      connected: boolean;
      equity: number;
      supportedAssets: string[];
    };
    mt5: {
      name: string;
      login: string;
      server: string;
      currency: string;
      isCentAccount: boolean;
      balance: number;
      connected: boolean;
      statusNote?: string | null;
      supportedAssets: string[];
    };
  };
}

export interface TradeBenchmarkSummary {
  recordCount: number;
  openCount: number;
  closedCount: number;
  scoredCount: number;
  unscoredClosedCount: number;
  wins: number;
  losses: number;
  breakeven: number;
  winRatePct: number | null;
  grossProfit: number;
  grossLoss: number;
  grossPnl: number;
  recordedFees: number;
  netPnlAfterRecordedFees: number;
  expectancy: number | null;
  averageWin: number | null;
  averageLoss: number | null;
  profitFactor: number | null;
  maxDrawdown: number;
  feeCoveragePct: number | null;
  pnlSources: Record<string, number>;
}

export interface TradeBenchmarkGroup extends TradeBenchmarkSummary {
  key: string;
}

export interface TradeBenchmarkResponse {
  generatedAt: string;
  summary: TradeBenchmarkSummary;
  byStrategy: TradeBenchmarkGroup[];
  bySymbol: TradeBenchmarkGroup[];
  byMode: TradeBenchmarkGroup[];
}

export interface BotScanPairTelemetry {
  symbol: string;
  mode: "swing" | "intraday";
  status:
    | "EXECUTED"
    | "REJECTED"
    | "SIGNAL_ONLY"
    | "HOLDING_ALIGNED"
    | "ALMOST_READY"
    | "BLOCKED_NEWS"
    | "BLOCKED_SESSION"
    | "WAITING"
    | "RANGING"
    | "CONFLICTED"
    | "ERROR";
  decision_reason: string;
  score: number;
  quality: string;
  side: "buy" | "sell" | null;
  h4_bias: string;
  h1_dir: string;
  m15_dir: string;
  m15_trigger: string | null;
  regime: string | null;
  news_blocked: boolean;
  news_reason: string | null;
  session_ok: boolean;
  session_reason: string | null;
  entry_price: number | null;
  stop_loss: number | null;
  take_profit: number | null;
  calculated_qty: number | null;
  execution_status: string | null;
  execution_error: string | null;
  ticket: string | null;
  checked_at: string;
}

export interface BotScanTelemetry {
  scannedAt: string;
  completedAt: string;
  mode: string;
  autoTrade: boolean;
  session: string;
  summary: {
    total: number;
    executed: number;
    rejected: number;
    readyOrAligned: number;
    almostReady: number;
    waiting: number;
    blocked: number;
  };
  pairs: BotScanPairTelemetry[];
}

export interface BotActivityLogEntry {
  timestamp: string;
  level: "info" | "success" | "warning" | "error";
  symbol: string | null;
  event: string;
  message: string;
}

export interface TradingBotStatus {
  edgeTrial?: {
    pairs: string[]; brokerTime: string | null; month: string; windowOpen: boolean;
    open: number; closed: number; wins: number; losses: number; pending: number; netUsd: number;
  } | null;
  isAlive: boolean;
  isScanning?: boolean;
  managedInProcess?: boolean;
  secondsSinceTick: number | null;
  autoTradeEnabled: boolean;
  mode: "swing" | "intraday";
  lastTickAt: string | null;
  lastScanAt: string | null;
  nextScanAt?: string | null;
  lastScanOutput?: string;
  guardian: {
    synced_closes?: number;
    broker_connected?: boolean;
    positions_checked?: number;
    promoted_count?: number;
    sync_error?: string | null;
    guardian_error?: string | null;
  };
  scanError: string | null;
  scanTelemetry?: BotScanTelemetry | null;
  activityLog?: BotActivityLogEntry[];
  commandHint: string;
}

export interface ScreenerMetrics {
  totalTrades: number;
  wins: number;
  losses: number;
  winRatePct: number;
  netProfit: number;
  returnPct: number;
  profitFactor: number;
  expectancy: number;
  maxDrawdownPct: number;
}

export interface ScreenerRow {
  symbol: string;
  timeframe: string;
  dataSource: string;
  barsChecked: number;
  playbookId: string;
  playbookName: string;
  playbookRegime: string;
  verdict: "PASS" | "MARGINAL" | "FAIL";
  full: ScreenerMetrics;
  outOfSample: ScreenerMetrics | null;
}

export interface StrategyScreenerResponse {
  generatedAt: string;
  timeframe: string;
  barsRequested: number;
  sessionFilter: string;
  breakevenAt1R: boolean;
  symbolsScanned: number;
  passCount: number;
  marginalCount: number;
  recommendedPairs: string[];
  leaderboard: ScreenerRow[];
  skipped: Array<{ symbol: string; reason: string }>;
}

export const api = {
  health: () => request<{ status: string; service: string }>("/health"),
  getSession: () => request<AdminSession>("/admin/session"),
  login: (email: string, password: string) =>
    request<AdminSession>("/admin/session", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: () =>
    request<AdminSession>("/admin/session", {
      method: "DELETE",
    }),
  getAgents: () => request<AgentConfig[]>("/agents"),
  getStrategyCatalog: () => request<StrategyRegistryItem[]>("/strategies/catalog"),
  createAgent: (payload: Omit<AgentConfig, "id" | "createdAt" | "updatedAt">) =>
    request<AgentConfig>("/agents", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateAgent: (id: string, payload: Omit<AgentConfig, "id" | "createdAt" | "updatedAt">) =>
    request<AgentConfig>(`/agents/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  getCandles: (symbol: string, timeframe: string, limit = 300, forceRefresh = false) =>
    request<Candle[]>(`/market-data/candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${limit}&forceRefresh=${forceRefresh}`),
  getMarketDataFeatures: (symbol: string, timeframe: string, limit = 500) =>
    request<MarketDataFeatureResponse>(`/market-data/features?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${limit}`),
  getMarketDataStatus: (symbol: string, timeframe: string) =>
    request<MarketDataStatusResponse>(`/market-data/status?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}`),
  getMarketDataSnapshots: (symbol: string, timeframe: string, limit = 5) =>
    request<MarketDataSnapshotSummary[]>(`/market-data/snapshots?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=${limit}`),
  getMarketDataSnapshot: (snapshotId: string) =>
    request<MarketDataSnapshotDetail>(`/market-data/snapshots/${encodeURIComponent(snapshotId)}`),
  getBacktests: () => request<BacktestResult[]>("/backtests"),
  runBacktest: (payload: BacktestRequest) =>
    request<BacktestResult>("/backtests", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getPaperAccount: () => request<PaperAccount>("/paper-trading/account"),
  placePaperOrder: (payload: Record<string, unknown>) =>
    request<{ sessionId: string; order: PaperOrder; account: PaperAccount }>("/paper-trading/orders", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getPaperSession: (sessionId: string) => request<Record<string, unknown>>(`/paper-trading/sessions/${sessionId}`),
  getSettings: () => request<SettingsResponse & { dashboard: Record<string, unknown> }>("/settings"),
  chat: (payload: Record<string, unknown>) =>
    request<AiChatResponse>("/ai/chat", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getChat: (threadId?: string) =>
    request<AiChatResponse>(
      `/ai/chat${threadId ? `?threadId=${encodeURIComponent(threadId)}` : ""}`,
    ),
  newChat: (threadId?: string) =>
    request<{ threadId: null; messages: [] }>(
      `/ai/chat${threadId ? `?threadId=${encodeURIComponent(threadId)}` : ""}`,
      { method: "DELETE" },
    ),

  // Forex & Alpaca Live Trading
  getForexPairs: () => request<ForexPair[]>("/forex/pairs"),
  updateForexPair: (symbol: string, payload: Partial<ForexPair>) =>
    request<ForexPair>(`/forex/pairs/${encodeURIComponent(symbol)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  getForexQuote: (symbol: string) => request<ForexQuote>(`/forex/quote/${encodeURIComponent(symbol)}`),
  getActiveBroker: () => request<BrokerGatewayResponse>("/trading/broker"),
  setActiveBroker: (broker: "alpaca" | "mt5") =>
    request<{ activeBroker: string; status: string }>("/trading/broker", {
      method: "POST",
      body: JSON.stringify({ broker }),
    }),
  getTradingAccount: () => request<TradingAccount>("/trading/account"),
  getTradingBotStatus: () => request<TradingBotStatus>("/trading/bot-status"),
  updateTradingBotStatus: (payload: {
    action?: "start" | "stop" | "scan_now";
    autoTradeEnabled?: boolean;
    mode?: "swing" | "intraday";
  }) =>
    request<TradingBotStatus>("/trading/bot-status", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  runStrategyScreener: (payload: {
    symbols?: string[];
    timeframe?: string;
    limit?: number;
    startingBalance?: number;
    riskPct?: number;
    atrStopMultiplier?: number;
    rewardRiskMultiple?: number;
    breakevenAt1R?: boolean;
    sessionFilter?: "all" | "london_ny";
  }) =>
    request<StrategyScreenerResponse>("/trading/strategy-screener", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  promoteScreenerWinners: (payload: {
    symbols: string[];
    playbook?: string;
    sessionFilter?: string;
    pauseOthers?: boolean;
  }) =>
    request<{ success: boolean; promotedSymbols: string[]; playbook: string }>(
      "/trading/strategy-screener/promote",
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),
  getTradingPositions: () => request<TradingPosition[]>("/trading/positions"),
  getTradingPositionDetails: (symbol: string) =>
    request<PositionDetailsResponse>(`/trading/positions/${encodeURIComponent(symbol)}`),
  protectTradingPosition: (
    symbol: string,
    payload: {
      protect_type: "trailing_stop" | "stop_loss" | "breakeven" | "bracket";
      trail_percent?: number;
      stop_loss?: number;
      take_profit?: number;
    },
  ) =>
    request<{
      success: boolean;
      symbol: string;
      protection_type: string;
      message: string;
      placed_orders: Array<{ type: string; id: string; stop_price?: number; trail_percent?: number; limit_price?: number }>;
      error?: string;
    }>(`/trading/positions/${encodeURIComponent(symbol)}`, {
      method: "POST",
      body: JSON.stringify({ action: "protect", ...payload }),
    }),
  getTradingPositionAiAdvice: (symbol: string) =>
    request<{
      success: boolean;
      symbol: string;
      ai_advice: string;
      suggested_trail_percent: number;
      suggested_stop_loss: number;
      suggested_take_profit: number;
      breakeven_price: number;
      details: PositionDetailsResponse;
      error?: string;
    }>(`/trading/positions/${encodeURIComponent(symbol)}`, {
      method: "POST",
      body: JSON.stringify({ action: "ai_advise" }),
    }),
  closeTradingPositionPartial: (
    symbol: string,
    payload: { percentage?: number; qty?: number },
  ) =>
    request<{
      success: boolean;
      symbol: string;
      closed_qty: number;
      remaining_qty: number;
      error?: string;
    }>(`/trading/positions/${encodeURIComponent(symbol)}`, {
      method: "POST",
      body: JSON.stringify({ action: "close_partial", ...payload }),
    }),
  closeTradingPosition: (symbol: string, qty?: number) =>
    request<{ success: boolean; symbol: string; closed_at_price?: number; error?: string }>(
      `/trading/positions/${encodeURIComponent(symbol)}${qty ? `?qty=${qty}` : ""}`,
      { method: "DELETE" },
    ),
  getTradingOrders: (limit = 50) => request<TradeLogItem[]>(`/trading/orders?limit=${limit}`),
  getTradeBenchmark: () => request<TradeBenchmarkResponse>("/trading/benchmark"),
  syncTradeBenchmark: () => request<{ connected: boolean; synced: number; complete?: boolean }>("/trading/benchmark", { method: "POST" }),
  reviewJournalTrade: (tradeId: string, payload: { followed_plan?: boolean | null; lesson_tag?: string; human_note?: string }) =>
    request<{ success: boolean; id: string }>(`/trading/journal/${encodeURIComponent(tradeId)}/review`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  placeTradingOrder: (payload: {
    symbol: string;
    side: "buy" | "sell";
    qty: number;
    order_type?: string;
    limit_price?: number;
    stop_loss?: number;
    take_profit?: number;
    ai_reasoning?: string;
    quantity_unit?: "units" | "lots";
  }) =>
    request<{ success: boolean; order_id: string; trade_log_id: string; entry_price: number; error?: string }>(
      "/trading/orders",
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify(payload),
      },
    ),
  cancelTradingOrder: (orderId: string) =>
    request<{ success: boolean; order_id: string; error?: string }>(`/trading/orders/${orderId}`, {
      method: "DELETE",
    }),
  getRiskRules: () => request<RiskRules>("/risk/rules"),
  updateRiskRules: (rules: Record<string, unknown>) =>
    request<{ status: string; rules: RiskRules }>("/risk/rules", {
      method: "PUT",
      body: JSON.stringify(rules),
    }),
  checkRisk: (payload: {
    symbol: string;
    side: string;
    qty: number;
    current_price?: number;
    stop_loss?: number;
    take_profit?: number;
  }) =>
    request<RiskAssessment>("/risk/check", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  runAgentCycle: (payload?: { agent_id?: string; symbol?: string; auto_trade?: boolean }) =>
    request<{
      timestamp: string;
      account: TradingAccount;
      scanned_pairs_count: number;
      signals: Array<{
        symbol: string;
        direction: string;
        confidence: number;
        confidence_pct: number;
        suggested_side: string;
        current_price: number;
        stop_loss: number | null;
        take_profit: number | null;
        rr_ratio: number;
        reasons: string[];
      }>;
      executed_trades: unknown[];
    }>("/ai/agent-cycle", {
      method: "POST",
      body: JSON.stringify(payload ?? {}),
    }),
  getSignals: () => request<AISignalItem[]>("/signals"),
  getEconomicCalendar: (symbol?: string) =>
    request<EconomicCalendarResponse>(`/market/economic-calendar${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`),
  getTradingSessions: () => request<TradingSessionsResponse>("/market/sessions"),
  getMultiTimeframeConfluence: (symbol: string) =>
    request<MTFConfluenceResponse>(`/market/mtf-confluence/${encodeURIComponent(symbol)}`),
};

export interface MarketDataQualityDiagnostics {
  valid: boolean;
  count: number;
  first_time: string | number;
  last_time: string | number;
  source: string;
  timeframe: string;
  checked_at: string;
  latest_bar_age_seconds: number;
  freshness_threshold_seconds: number;
  freshness: "recent" | "stale";
  gap_count: number;
  missing_intervals_estimate: number;
  gap_policy: string;
}

export interface MarketFeatureValues {
  return1Pct: number | null;
  return3Pct: number | null;
  return6Pct: number | null;
  return12Pct: number | null;
  ema20: number | null;
  ema50: number | null;
  ema200: number | null;
  ema20Vs50Pct: number | null;
  ema50Vs200Pct: number | null;
  closeVsEma200Pct: number | null;
  rsi14: number | null;
  atr14: number | null;
  atrPct: number | null;
  volatility20Pct: number | null;
  bollingerWidth20Pct: number | null;
  volumeZScore20: number | null;
  candleRangePct: number;
  candleBodyPct: number;
  signedCandleBodyPct: number;
  closeLocation: number | null;
  spreadPips: number | null;
  spreadCostPct: number | null;
}

export interface MarketFeatureSeriesRow {
  index: number;
  time: string;
  features: MarketFeatureValues;
}

export interface MarketRegimeSeriesRow {
  index: number;
  time: string;
  regime: "UPTREND" | "DOWNTREND" | "RANGE" | "HIGH_VOLATILITY" | "UNCERTAIN";
  trendBias: "UPTREND" | "DOWNTREND" | "RANGE" | "UNCERTAIN";
  classificationReady: boolean;
  reason: string;
  volatility20Pct: number | null;
  highVolatilityThreshold: number | null;
  volatilityPercentileVsHistory: number | null;
  volatilityReferenceSamples: number;
  liquidityStatus: "not_assessed";
  executionAuthority: "none";
}

export interface MarketRegimeResponse {
  classifierVersion: string;
  featureSetVersion: string | null;
  symbol: string;
  timeframe: string;
  asOf: string;
  barCount: number;
  ready: boolean;
  regime: MarketRegimeSeriesRow["regime"];
  trendBias: MarketRegimeSeriesRow["trendBias"];
  reason: string;
  liquidityStatus: "not_assessed";
  executionAuthority: "none";
  latest: MarketRegimeSeriesRow;
  thresholds: Record<string, number | string>;
  series: MarketRegimeSeriesRow[];
}

export interface StrategyRegistryItem {
  strategy_id: string;
  name: string;
  version: string;
  description: string;
  engine: string;
  required_features: string[];
  eligible_regimes: string[];
  minimum_bars: number;
  regime_policy: string;
  implementation_status: string;
  execution_authority: "none";
  aliases: string[];
}

export interface MarketDataFeatureResponse {
  featureSetVersion: string;
  symbol: string;
  timeframe: string;
  source: string;
  asOf: string;
  barCount: number;
  requiredBars: number;
  warmupBars: number;
  ready: boolean;
  abstainReason: string | null;
  featureDefinitions: Record<string, string>;
  regime: MarketRegimeResponse;
  latest: MarketFeatureValues;
  series: MarketFeatureSeriesRow[];
}

export interface MarketDataSnapshotSummary {
  id: string;
  symbol: string;
  timeframe: string;
  source: string;
  firstBarAt: string;
  lastBarAt: string;
  candleCount: number;
  capturedAt: string;
  contentSha256: string;
  validation: Record<string, unknown>;
  metadata: Record<string, unknown>;
}

export interface MarketDataSnapshotDetail extends MarketDataSnapshotSummary {
  candles: Candle[];
}

export interface MarketDataStatusResponse {
  available: boolean;
  symbol: string;
  timeframe: string;
  source?: string;
  isRealData?: boolean;
  latestBarTime?: string | null;
  checkedAt?: string;
  quality?: MarketDataQualityDiagnostics | null;
  error?: string;
}

export interface EconomicCalendarResponse {
  calendar?: { source: string; is_live: boolean; is_stale: boolean };
  events: Array<{
    id: string;
    currency: string;
    name: string;
    impact: string;
    scheduled_time: string;
    minutes_away: number;
    forecast?: string;
    previous?: string;
  }>;
  shield_status?: {
    symbol: string;
    is_blocked: boolean;
    reason: string | null;
    event?: any;
  } | null;
}

export interface TradingSessionsResponse {
  current_utc_time: string;
  current_hour_utc: number;
  primary_session: string;
  active_sessions: string[];
  liquidity_rating: string;
  liquidity_score: number;
  favorable_for_trading: boolean;
  advice: string;
  is_london_ny_overlap: boolean;
  is_rollover: boolean;
}

export interface MTFConfluenceResponse {
  symbol: string;
  normalized_symbol: string;
  macro_bias_4h: "BULLISH" | "BEARISH" | "CONSOLIDATION";
  h4: { direction: string; confidence_pct: number; price: number; ema200: number; ema50: number; rsi: number };
  h1: { direction: string; confidence_pct: number; rsi: number; macd_histogram: number };
  m15: { direction: string; confidence_pct: number; rsi: number; atr_pips: number };
  is_aligned: boolean;
  confluence_quality: string;
  composite_score: number;
  rejection_reason?: string | null;
  suggested_side?: "buy" | "sell" | null;
  entry_price: number;
  stop_loss: number | null;
  take_profit: number | null;
  rr_ratio: number;
}
