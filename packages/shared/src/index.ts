import { z } from "zod";

export const timeframeSchema = z.enum(["1m", "5m", "15m", "1h", "4h", "1d"]);
export type Timeframe = z.infer<typeof timeframeSchema>;

export const rewardStyleSchema = z.enum(["aggressive", "balanced", "conservative"]);
export type RewardStyle = z.infer<typeof rewardStyleSchema>;

export const holdingBehaviorSchema = z.enum(["short-term", "swing", "long-term"]);
export type HoldingBehavior = z.infer<typeof holdingBehaviorSchema>;

export const tradeSideSchema = z.enum(["buy", "sell"]);
export type TradeSide = z.infer<typeof tradeSideSchema>;

export const candleSchema = z.object({
  time: z.string(),
  open: z.number(),
  high: z.number(),
  low: z.number(),
  close: z.number(),
  volume: z.number(),
  // Present on candles fetched from the backend. Optional for imported
  // historical files created before data provenance was introduced.
  source: z.string().optional(),
});
export type Candle = z.infer<typeof candleSchema>;

export const strategySchema = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  enabled: z.boolean(),
});
export type Strategy = z.infer<typeof strategySchema>;

export const agentConfigSchema = z.object({
  id: z.string(),
  name: z.string().min(2).max(80),
  type: z.enum(["template", "custom"]),
  rewardStyle: rewardStyleSchema,
  riskTolerance: z.number().min(0).max(1),
  holdingBehavior: holdingBehaviorSchema,
  strategies: z.array(strategySchema).default([]),
  createdAt: z.string().optional(),
  updatedAt: z.string().optional(),
});
export type AgentConfig = z.infer<typeof agentConfigSchema>;

export const upsertAgentSchema = agentConfigSchema.omit({
  id: true,
  createdAt: true,
  updatedAt: true,
});
export type UpsertAgentInput = z.infer<typeof upsertAgentSchema>;

export const marketDataQuerySchema = z.object({
  symbol: z.string().min(3).transform((value) => value.toUpperCase()),
  timeframe: timeframeSchema,
  limit: z.coerce.number().int().min(50).max(5000).default(500),
  forceRefresh: z.coerce.boolean().optional().default(false),
});
export type MarketDataQuery = z.infer<typeof marketDataQuerySchema>;

export const backtestSettingsSchema = z.object({
  startingBalance: z.number().positive().default(10000),
  feeRate: z.number().min(0).max(0.02).default(0.001),
  slippageRate: z.number().min(0).max(0.02).default(0.0005),
  positionSizeFraction: z.number().min(0.05).max(1).default(0.95),
  spreadPips: z.number().min(0).max(100).optional(),
  riskPct: z.number().min(0.0005).max(0.05).default(0.01),
  atrStopMultiplier: z.number().min(0.5).max(5).default(1.5),
  rewardRiskMultiple: z.number().min(1).max(5).default(2),
  allowShort: z.boolean().default(true),
  breakevenAt1R: z.boolean().optional().default(true),
  oppositeSignalExit: z.boolean().optional().default(false),
  sessionFilter: z.enum(["all", "london_ny"]).optional().default("all"),
});
export type BacktestSettings = z.infer<typeof backtestSettingsSchema>;

export const backtestRequestSchema = z.object({
  symbol: z.string().min(3).transform((value) => value.toUpperCase()),
  timeframe: timeframeSchema,
  candles: z.array(candleSchema).optional(),
  limit: z.number().int().min(50).max(5000).optional(),
  agent: upsertAgentSchema.extend({
    id: z.string().optional(),
    strategies: z.array(strategySchema).min(1),
  }),
  settings: backtestSettingsSchema.default({
    startingBalance: 10000,
    feeRate: 0.001,
    slippageRate: 0.0005,
    positionSizeFraction: 0.95,
    riskPct: 0.01,
    atrStopMultiplier: 1.5,
    rewardRiskMultiple: 2,
    allowShort: true,
    breakevenAt1R: true,
    oppositeSignalExit: false,
  }),
});
export type BacktestRequest = z.infer<typeof backtestRequestSchema>;

export const equityPointSchema = z.object({
  time: z.string(),
  value: z.number(),
});
export type EquityPoint = z.infer<typeof equityPointSchema>;

export const executedTradeSchema = z.object({
  id: z.string(),
  type: tradeSideSchema,
  price: z.number(),
  time: z.string(),
  quantity: z.number(),
  notional: z.number(),
  feePaid: z.number(),
  profit: z.number().optional(),
  reason: z.string(),
});
export type ExecutedTrade = z.infer<typeof executedTradeSchema>;

export const backtestMetricsSchema = z.object({
  totalReturnPct: z.number(),
  totalProfit: z.number(),
  maxDrawdownPct: z.number(),
  sharpeRatio: z.number(),
  winRate: z.number(),
  totalTrades: z.number().int(),
  endingBalance: z.number(),
  benchmarkReturnPct: z.number(),
  benchmarkEndingBalance: z.number(),
  excessReturnPct: z.number(),
  profitFactor: z.number(),
  expectancy: z.number(),
  exposureTimePct: z.number(),
});
export type BacktestMetrics = z.infer<typeof backtestMetricsSchema>;

export const backtestValidationSchema = z.object({
  candlesChecked: z.number().int(),
  isSorted: z.boolean(),
  dataSource: z.string().optional(),
  strategyVersion: z.string().optional(),
  warnings: z.array(z.string()),
  diagnostics: z.record(z.unknown()).optional(),
});
export type BacktestValidation = z.infer<typeof backtestValidationSchema>;

export const backtestWalkForwardWindowSchema = z.object({
  index: z.number().int(),
  trainStart: z.string(),
  trainEnd: z.string(),
  testStart: z.string(),
  testEnd: z.string(),
  trainReturnPct: z.number(),
  trainBenchmarkReturnPct: z.number(),
  testReturnPct: z.number(),
  testBenchmarkReturnPct: z.number(),
  testExcessReturnPct: z.number(),
  testSharpeRatio: z.number(),
  testMaxDrawdownPct: z.number(),
  testTotalTrades: z.number().int(),
});
export type BacktestWalkForwardWindow = z.infer<typeof backtestWalkForwardWindowSchema>;

export const backtestWalkForwardSchema = z.object({
  available: z.boolean(),
  verdict: z.string(),
  trainCandlesPerWindow: z.number().int(),
  testCandlesPerWindow: z.number().int(),
  windowCount: z.number().int(),
  benchmarkBeatRatePct: z.number(),
  profitableWindowPct: z.number(),
  averageTestReturnPct: z.number(),
  averageTestBenchmarkReturnPct: z.number(),
  averageTestExcessReturnPct: z.number(),
  averageTestSharpeRatio: z.number(),
  averageTestDrawdownPct: z.number(),
  warnings: z.array(z.string()),
  windows: z.array(backtestWalkForwardWindowSchema),
});
export type BacktestWalkForward = z.infer<typeof backtestWalkForwardSchema>;

export const modelFeatureContributionSchema = z.object({
  name: z.string(),
  label: z.string(),
  value: z.number(),
  contribution: z.number(),
  effect: z.enum(["supports_upside", "leans_downside"]),
  detail: z.string(),
});
export type ModelFeatureContribution = z.infer<typeof modelFeatureContributionSchema>;

export const modelExplanationSchema = z.object({
  summary: z.string(),
  reasoning: z.array(z.string()),
  caveats: z.array(z.string()),
  asOf: z.string(),
});
export type ModelExplanation = z.infer<typeof modelExplanationSchema>;

export const backtestModelAnalysisSchema = z.object({
  available: z.boolean(),
  modelType: z.string(),
  labelHorizonBars: z.number().int(),
  trainSamples: z.number().int(),
  testSamples: z.number().int(),
  featuresUsed: z.array(z.string()),
  performance: z.object({
    trainAccuracyPct: z.number(),
    testAccuracyPct: z.number(),
    testPrecisionPct: z.number(),
    testRecallPct: z.number(),
    testAverageForwardReturnPct: z.number(),
    predictedLongHitRatePct: z.number(),
  }),
  signal: z.object({
    asOf: z.string(),
    action: z.enum(["buy", "hold", "sell"]),
    confidencePct: z.number(),
    probabilityUpPct: z.number(),
    probabilityDownPct: z.number(),
  }),
  topFeatures: z.array(modelFeatureContributionSchema),
  explanation: modelExplanationSchema,
  tuning: z.object({
    enabled: z.boolean(),
    adaptationMode: z.string(),
    objective: z.string(),
    candidateCount: z.number().int(),
    trainSamples: z.number().int(),
    validationSamples: z.number().int(),
    testSamples: z.number().int(),
    selectedConfig: z.object({
      horizonBars: z.number().int(),
      learningRate: z.number(),
      regularization: z.number(),
      buyThreshold: z.number(),
      sellThreshold: z.number(),
      epochs: z.number().int(),
    }),
    bestValidationScore: z.number(),
    validationPerformance: z.object({
      accuracyPct: z.number(),
      precisionPct: z.number(),
      recallPct: z.number(),
      predictedLongHitRatePct: z.number(),
      predictedLongCount: z.number().int(),
      averageForwardReturnPct: z.number(),
    }),
    topTrials: z.array(
      z.object({
        validationScore: z.number(),
        horizonBars: z.number().int(),
        learningRate: z.number(),
        regularization: z.number(),
        buyThreshold: z.number(),
        sellThreshold: z.number(),
        accuracyPct: z.number(),
        precisionPct: z.number(),
        recallPct: z.number(),
        predictedLongHitRatePct: z.number(),
        predictedLongCount: z.number().int(),
        averageForwardReturnPct: z.number(),
      }),
    ),
  }),
});
export type BacktestModelAnalysis = z.infer<typeof backtestModelAnalysisSchema>;

export const marketDataSnapshotSummarySchema = z.object({
  id: z.string(),
  symbol: z.string(),
  timeframe: timeframeSchema,
  source: z.string(),
  firstBarAt: z.string(),
  lastBarAt: z.string(),
  candleCount: z.number().int(),
  capturedAt: z.string(),
  contentSha256: z.string().length(64),
  validation: z.record(z.string(), z.unknown()),
  metadata: z.record(z.string(), z.unknown()),
});
export type MarketDataSnapshotSummary = z.infer<typeof marketDataSnapshotSummarySchema>;

export const strategyContractSchema = z.object({
  engine: z.string(),
  strategies: z.array(z.object({
    id: z.string(),
    version: z.string(),
    implementationStatus: z.string(),
    requiredFeatures: z.array(z.string()),
    eligibleRegimes: z.array(z.string()),
    minimumBars: z.number().int(),
    regimePolicy: z.string(),
    executionAuthority: z.literal("none"),
  })),
  executionAuthority: z.literal("none"),
});
export type StrategyContract = z.infer<typeof strategyContractSchema>;

export const backtestResultSchema = z.object({
  id: z.string(),
  symbol: z.string(),
  timeframe: timeframeSchema,
  dataSnapshot: marketDataSnapshotSummarySchema.nullable().optional(),
  strategyContract: strategyContractSchema.nullable().optional(),
  agent: agentConfigSchema,
  settings: backtestSettingsSchema,
  metrics: backtestMetricsSchema,
  validation: backtestValidationSchema,
  walkForward: backtestWalkForwardSchema.optional(),
  modelAnalysis: backtestModelAnalysisSchema.optional(),
  equityCurve: z.array(equityPointSchema),
  trades: z.array(executedTradeSchema),
  createdAt: z.string(),
});
export type BacktestResult = z.infer<typeof backtestResultSchema>;

export const loginRequestSchema = z.object({
  email: z.string().email(),
  password: z.string().min(8),
});
export type LoginRequest = z.infer<typeof loginRequestSchema>;

export const adminSessionSchema = z.object({
  isAuthenticated: z.boolean(),
  email: z.string().email().nullable(),
});
export type AdminSession = z.infer<typeof adminSessionSchema>;

export const paperOrderRequestSchema = z.object({
  symbol: z.string().min(3).transform((value) => value.toUpperCase()),
  side: tradeSideSchema,
  quantity: z.number().positive().optional(),
  notional: z.number().positive().optional(),
  timeframe: timeframeSchema.default("1h"),
  sessionId: z.string().optional(),
}).refine((value) => value.quantity || value.notional, {
  message: "quantity or notional is required",
  path: ["quantity"],
});
export type PaperOrderRequest = z.infer<typeof paperOrderRequestSchema>;

export const paperPositionSchema = z.object({
  id: z.string(),
  symbol: z.string(),
  quantity: z.number(),
  averageEntryPrice: z.number(),
  marketPrice: z.number(),
  marketValue: z.number(),
  unrealizedPnl: z.number(),
  updatedAt: z.string(),
});
export type PaperPosition = z.infer<typeof paperPositionSchema>;

export const paperOrderSchema = z.object({
  id: z.string(),
  symbol: z.string(),
  side: tradeSideSchema,
  quantity: z.number(),
  fillPrice: z.number(),
  notional: z.number(),
  feePaid: z.number(),
  realizedPnl: z.number(),
  status: z.enum(["filled"]),
  createdAt: z.string(),
});
export type PaperOrder = z.infer<typeof paperOrderSchema>;

export const paperRiskPolicySchema = z.object({
  tradingEnabled: z.boolean(),
  maxOrderNotional: z.number(),
  maxOpenPositions: z.number().int(),
  maxDailyLoss: z.number(),
  currentOpenPositions: z.number().int(),
  dailyRealizedLoss: z.number(),
});
export type PaperRiskPolicy = z.infer<typeof paperRiskPolicySchema>;

export const paperAccountSchema = z.object({
  id: z.string(),
  cashBalance: z.number(),
  equity: z.number(),
  realizedPnl: z.number(),
  updatedAt: z.string(),
  positions: z.array(paperPositionSchema),
  recentOrders: z.array(paperOrderSchema),
  riskPolicy: paperRiskPolicySchema,
});
export type PaperAccount = z.infer<typeof paperAccountSchema>;

export const paperSessionSchema = z.object({
  id: z.string(),
  createdAt: z.string(),
  orders: z.array(paperOrderSchema),
  positions: z.array(paperPositionSchema),
  cashBalance: z.number(),
  equity: z.number(),
});
export type PaperSession = z.infer<typeof paperSessionSchema>;

export const aiChatRequestSchema = z.object({
  threadId: z.string().optional(),
  message: z.string().min(1),
  symbol: z.string().optional(),
  timeframe: timeframeSchema.optional(),
  agentId: z.string().optional(),
  backtestId: z.string().optional(),
  tradeId: z.string().optional(),
  replayTime: z.string().optional(),
  playbackIndex: z.number().int().min(0).optional(),
});
export type AiChatRequest = z.infer<typeof aiChatRequestSchema>;

export const aiMessageSchema = z.object({
  id: z.string(),
  role: z.enum(["user", "assistant", "tool"]),
  content: z.string(),
  createdAt: z.string(),
});
export type AiMessage = z.infer<typeof aiMessageSchema>;

export const aiChatResponseSchema = z.object({
  threadId: z.string(),
  reply: z.string(),
  messages: z.array(aiMessageSchema),
});
export type AiChatResponse = z.infer<typeof aiChatResponseSchema>;

export const settingsResponseSchema = z.object({
  planName: z.string(),
  monthlyUsage: z.object({
    backtests: z.number().int(),
    aiMessages: z.number().int(),
    paperOrders: z.number().int(),
  }),
  liveTradingStatus: z.literal("coming_soon"),
  systemStatus: z.object({
    databaseEngine: z.string(),
    sqliteMode: z.boolean(),
    geminiConfigured: z.boolean(),
    marketDataProviderUrl: z.string(),
    marketDataFallbackMode: z.string(),
    paperTradingEnabled: z.boolean(),
    liveTradingEnabled: z.boolean(),
  }),
  riskPolicy: paperRiskPolicySchema,
});
export type SettingsResponse = z.infer<typeof settingsResponseSchema>;

export const dashboardSnapshotSchema = z.object({
  latestBacktests: z.array(backtestResultSchema).default([]),
  paperAccount: paperAccountSchema.nullable(),
  watchlist: z.array(
    z.object({
      symbol: z.string(),
      lastPrice: z.number(),
      changePct: z.number(),
    }),
  ),
});
export type DashboardSnapshot = z.infer<typeof dashboardSnapshotSchema>;

export const DEFAULT_STRATEGIES: Strategy[] = [
  {
    id: "trend-breakout-v1",
    name: "Trend Breakout v1",
    description: "H4 bias -> H1 confirm -> M15 trigger with ATR stops, regime gate, next-bar fills.",
    enabled: true,
  },
  {
    id: "trend-following",
    name: "Trend Following (legacy)",
    description: "EMA crossover entries with momentum-aware exits. Kept for backward compatibility.",
    enabled: false,
  },
  {
    id: "mean-reversion",
    name: "Mean Reversion",
    description: "Bollinger Band fades filtered by RSI exhaustion.",
    enabled: false,
  },
];

export const DEFAULT_AGENT_TEMPLATE: AgentConfig = {
  id: "template-trend-balanced",
  name: "Trend Research Template",
  type: "template",
  rewardStyle: "balanced",
  riskTolerance: 0.4,
  holdingBehavior: "short-term",
  strategies: DEFAULT_STRATEGIES,
};

// -------------------------------------------------------------
// Forex & Alpaca Live Trading Contracts
// -------------------------------------------------------------
export const forexQuoteSchema = z.object({
  symbol: z.string(),
  normalized_symbol: z.string().optional(),
  bid: z.number(),
  ask: z.number(),
  mid: z.number(),
  spread_pips: z.number(),
  timestamp: z.string(),
});
export type ForexQuote = z.infer<typeof forexQuoteSchema>;

export const forexPairConfigSchema = z.object({
  id: z.string(),
  symbol: z.string(),
  normalizedSymbol: z.string(),
  isWatched: z.boolean(),
  defaultQty: z.number(),
  notes: z.string(),
  quote: forexQuoteSchema,
});
export type ForexPair = z.infer<typeof forexPairConfigSchema>;

export const tradingAccountSchema = z.object({
  mode: z.string(),
  broker: z.string().optional(),
  brokerName: z.string().optional(),
  accountNumber: z.string().optional(),
  account_id: z.string().optional(),
  status: z.string().optional(),
  currency: z.string(),
  equity: z.number(),
  cash: z.number().optional(),
  balance: z.number().optional(),
  margin: z.number().optional(),
  marginFree: z.number().optional(),
  marginLevel: z.number().optional(),
  leverage: z.number().optional(),
  isCentAccount: z.boolean().optional(),
  connected: z.boolean().optional(),
  buying_power: z.number().optional(),
  portfolio_value: z.number().optional(),
  pattern_day_trader: z.boolean().optional(),
  trading_blocked: z.boolean().optional(),
  openPositionsCount: z.number().int().optional(),
  totalUnrealizedPnl: z.number().optional(),
  riskRules: z.record(z.unknown()).optional(),
});
export type TradingAccount = z.infer<typeof tradingAccountSchema>;

export const tradingPositionSchema = z.object({
  symbol: z.string(),
  raw_symbol: z.string(),
  qty: z.number(),
  side: z.string(),
  avg_entry_price: z.number(),
  current_price: z.number(),
  market_value: z.number(),
  cost_basis: z.number(),
  unrealized_pnl: z.number(),
  unrealized_pnl_pct: z.number(),
  change_today: z.number().optional(),
});
export type TradingPosition = z.infer<typeof tradingPositionSchema>;

export const tradeLogSchema = z.object({
  id: z.string(),
  alpaca_order_id: z.string().nullable(),
  agent_id: z.string().nullable(),
  agent_name: z.string().optional(),
  symbol: z.string(),
  side: z.string(),
  qty: z.number(),
  entry_price: z.number().nullable(),
  exit_price: z.number().nullable(),
  stop_loss: z.number().nullable(),
  take_profit: z.number().nullable(),
  realized_pnl: z.number().nullable(),
  pnl_source: z.string().optional(),
  closed_at: z.string().nullable().optional(),
  status: z.string(),
  ai_reasoning: z.string(),
  mode: z.string(),
  created_at: z.string(),
  strategy_version: z.string().optional(),
  regime: z.string().optional(),
  votes: z.record(z.unknown()).optional(),
  session: z.string().optional(),
  news_state: z.string().optional(),
  spread_pips: z.number().nullable().optional(),
  fee_paid: z.number().nullable().optional(),
  mfe_r: z.number().nullable().optional(),
  mae_r: z.number().nullable().optional(),
  exit_reason: z.string().optional(),
  followed_plan: z.boolean().nullable().optional(),
  lesson_tag: z.string().optional(),
  human_note: z.string().optional(),
});
export type TradeLogItem = z.infer<typeof tradeLogSchema>;

export const riskRulesSchema = z.object({
  max_risk_pct: z.number().optional(),
  max_positions: z.number().optional(),
  daily_loss_limit_pct: z.number().optional(),
  daily_profit_target_usd: z.number().optional(),
  daily_profit_target_mode: z.enum(["pause_entries", "close_all_and_lock"]).optional(),
  min_rr_ratio: z.number().optional(),
  require_stop_loss: z.boolean().optional(),
  max_position_pct: z.number().optional(),
});
export type RiskRules = z.infer<typeof riskRulesSchema>;

export const riskAssessmentSchema = z.object({
  approved: z.boolean(),
  reason: z.string(),
  suggested_qty: z.number().optional(),
  risk_amount_usd: z.number().optional(),
  risk_pct: z.number().optional(),
  rr_ratio: z.number().optional(),
});
export type RiskAssessment = z.infer<typeof riskAssessmentSchema>;

export const aiSignalSchema = z.object({
  id: z.string(),
  agentName: z.string(),
  symbol: z.string(),
  timeframe: z.string(),
  direction: z.enum(["long", "short", "neutral"]),
  confidence: z.number(),
  confidencePct: z.number(),
  reasoning: z.string(),
  indicators: z.record(z.unknown()),
  actedOn: z.boolean(),
  tradeLogId: z.string().nullable(),
  createdAt: z.string(),
});
export type AISignalItem = z.infer<typeof aiSignalSchema>;
