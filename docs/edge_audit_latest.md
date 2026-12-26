# Strategy Edge Audit Report (`trend-breakout-v1`)

- **Generated:** 2026-12-06 12:16 UTC
- **Requested Bars:** 1500 | **Sim Balance:** $1,000.00 | **Risk/Trade:** 1.0%
- **Data:** Existing MT5 snapshot, 2026-09-02 through 2026-11-30; a fresh MT5 fetch timed out, and network fallback was blocked. The audit reused the saved snapshot.
- **PASS Criteria:** ≥40 trades, PF ≥1.25, return >0%, max DD ≤15%, ≥3 walk-forward windows, positive average test return and excess return, ≥50% profitable windows, ≥60% benchmark-beating windows, known source, and explicit FX spread and fee assumptions.
- **Cost/provenance note:** This run used an explicit 0.8 pip FX spread and the engine's default 0.0 fee rate because no commission input was supplied. Costs are incomplete for promotion purposes. These historical simulations are not evidence of future profitability.

| Verdict | Symbol | TF | Bars | +1R BE | Trades | Win% | PF | Return% | Max DD% | Walk-Forward |
| :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **KILL** | EUR/USD | 1h | 1500 | OFF | 88 | 39.8% | 1.13 | +1.03% | 1.79% | pass |
| **KILL** | EUR/USD | 1h | 1500 | ON | 113 | 27.4% | 1.00 | -0.01% | 1.91% | pass |

## Out-of-sample and provenance details

| Symbol | TF | BE | Data dates | Saved snapshot fallback | WF windows | Avg test return% | Avg excess% | Profitable windows% | Beat benchmark% | Source | Cost assumptions | Snapshot | Run |
| :--- | :--- | :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- | :--- |
| EUR/USD | 1h | OFF | 2026-09-02 to 2026-11-30 | yes | 3 | +0.28 | +1.52 | 33.3 | 100.0 | mt5 | spread=0.8; fee=0.0 (incomplete) | `4aa7e48c-b38f-4d3c-ae6f-a73d47d2f5fa` | `44d9e91d-0ff3-4ed1-930c-f44445f20212` |
| EUR/USD | 1h | ON | 2026-09-02 to 2026-11-30 | yes | 3 | +0.10 | +1.34 | 33.3 | 66.7 | mt5 | spread=0.8; fee=0.0 (incomplete) | `4aa7e48c-b38f-4d3c-ae6f-a73d47d2f5fa` | `e7ce4736-5f44-4b1c-a558-97183c6ba4c6` |
