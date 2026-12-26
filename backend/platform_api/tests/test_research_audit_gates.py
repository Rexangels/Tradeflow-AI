from django.test import SimpleTestCase

from platform_api.management.commands.audit_demo_journal import _bucket_stats, _has_verified_protection
from platform_api.management.commands.audit_strategy_edge import _classify_edge
from platform_api.models import TradeLog


class ResearchAuditGateTests(SimpleTestCase):
    def setUp(self):
        self.holdout = dict(totalTrades=45, losses=15, profitFactor=1.4, maxDrawdownPct=8, expectancy=.2)
        self.good_walk_forward = {
            "available": True, "verdict": "pass", "testTrades": 48, "netExpectancy": 0.1,
            "windowCount": 3,
            "averageTestReturnPct": 0.5,
            "averageTestExcessReturnPct": 0.2,
            "profitableWindowPct": 66.7,
            "benchmarkBeatRatePct": 66.7,
        }

    def test_edge_pass_requires_positive_walk_forward_results(self):
        self.assertEqual(
            _classify_edge(45, 1.4, 4, 8, self.good_walk_forward, holdout=self.holdout),
            "PASS",
        )
        bad_walk_forward = {**self.good_walk_forward, "averageTestReturnPct": -0.1}
        self.assertEqual(
            _classify_edge(45, 1.4, 4, 8, bad_walk_forward, holdout=self.holdout),
            "KILL",
        )

    def test_edge_pass_requires_provenance_and_costs(self):
        self.assertEqual(
            _classify_edge(45, 1.4, 4, 8, self.good_walk_forward, holdout=self.holdout, costs_complete=False),
            "KILL",
        )
        self.assertEqual(
            _classify_edge(45, 1.4, 4, 8, self.good_walk_forward, holdout=self.holdout, provenance_ok=False),
            "KILL",
        )

    def test_demo_stats_subtract_recorded_fees(self):
        trade = TradeLog(realized_pnl=12.0, fee_paid=2.0)
        stats = _bucket_stats([trade])
        self.assertEqual(stats["net_pnl"], 10.0)
        self.assertEqual(stats["expectancy_usd"], 10.0)

    def test_protection_gate_requires_verified_broker_protection(self):
        verified = TradeLog(execution_audit={"broker_protection": {"verified": True}})
        unverified = TradeLog(execution_audit={"broker_protection": {"verified": False}})
        self.assertTrue(_has_verified_protection(verified))
        self.assertFalse(_has_verified_protection(unverified))
