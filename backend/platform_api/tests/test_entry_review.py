from django.test import SimpleTestCase, TestCase
from platform_api.services.trend_breakout import confirm_swing_entry, execution_levels


class EntryReviewTests(SimpleTestCase):
    def setUp(self):
        self.bars = [dict(open=101, high=102, low=100.2, close=101.2) for _ in range(21)]
        self.ind = dict(atr=1, ema20=100, rsi=60)

    def review(self):
        return confirm_swing_entry('buy', 'long', 1, self.bars, self.ind)

    def test_proximity_is_not_a_touch(self):
        self.assertEqual(self.review(), 'no_touch_or_break')
        self.bars[-2]['low'] = 99
        self.assertIsNone(self.review())

    def test_breakout_does_not_override_exhaustion(self):
        self.bars[-1].update(close=103, high=104)
        self.assertEqual(self.review(), 'extended')
        self.ind.update(atr=3, rsi=69)
        self.assertEqual(self.review(), 'extended')
        self.ind.update(rsi=65)
        self.assertIsNone(self.review())

    def test_short_requires_confirmation(self):
        self.bars[-1].update(open=101, low=98, close=99)
        for h1, slope, expected in [('neutral',-1,'neutral_h1'),('short',1,'opposing_h4_slope'),('short',-1,None)]:
            self.assertEqual(confirm_swing_entry('sell',h1,slope,self.bars,dict(self.ind,rsi=40)),expected)

    def test_quote_side_and_reward(self):
        for side, entry in [('buy',1.1001),('sell',1.1)]:
            px,sl,tp,rr = execution_levels('EURUSD',side,{'atr':.0005},{},{'atr':.001},'swing',
                                           {'ask':1.1001,'bid':1.1})
            self.assertEqual(px,entry)
            self.assertAlmostEqual(tp-px, (px-sl)*rr)

    def test_breakout_must_confirm_side_and_slope(self):
        from platform_api.services.trend_breakout import confirmed_breakout
        self.bars[-1].update(close=103, high=104)
        self.assertTrue(confirmed_breakout("buy","long",1,self.bars))
        self.assertFalse(confirmed_breakout("buy","long",-1,self.bars))
        self.assertFalse(confirmed_breakout("sell","short",-1,self.bars))


class DecisionAuditTests(TestCase):
    def test_original_intraday_decision_overrides_swing_snapshot(self):
        from django.contrib.auth.models import User
        from platform_api.models import Agent, AISignal, TradeLog
        from platform_api.services.order_execution import OrderExecutionService
        from django.core.management import call_command
        from io import StringIO
        user = User.objects.create_user(username="review")
        agent = Agent.objects.create(owner=user, name="Review", type="custom", reward_style="balanced",
                                     risk_tolerance=.01, holding_behavior="swing", strategies=[])
        signal = AISignal.objects.create(agent=agent, symbol="GBP/USD", direction="short", timeframe="15m",
                                         confidence=.92, indicators={"source":"scan_markets","mode":"intraday",
                                                                    "composite_score":92.0})
        trade = TradeLog.objects.create(agent=agent, symbol="GBP/USD", side="sell", qty=1,
                                        entry_price=1.2, status="closed", mode="mt5_live",
                                        realized_pnl=-.01, votes={"score":94.0})
        OrderExecutionService._link_signal(signal.id,trade)
        trade.refresh_from_db()
        self.assertEqual(trade.votes["score"],92.0)
        TradeLog.objects.filter(pk=trade.pk).update(votes={"score":94.0})
        out = StringIO()
        call_command("audit_demo_journal",mode="mt5_live",stdout=out)
        self.assertIn("intraday 92.0",out.getvalue())
