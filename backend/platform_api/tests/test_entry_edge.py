import os
from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch

from platform_api.services.entry_edge import allows_entry, eligible, qualifies


class EdgeTests(TestCase):
    def test_small_or_concentrated_history(self):
        self.assertFalse(qualifies([(i%4, 1) for i in range(19)]))
        self.assertFalse(qualifies([(1, 20), (2, 1), (3, 1)] + [(4,-1)]*17))
        self.assertTrue(qualifies([(i%4, 1) for i in range(20)]))

    def test_no_current_month_leakage(self):
        history = [(i%4+1,'EURUSD','15-19','mid','wide',1) for i in range(20)]
        args = 'EURUSD','15-19','mid','wide'
        self.assertFalse(eligible(history,4,*args))
        self.assertTrue(eligible(history,5,*args))
        self.assertFalse(eligible(history,5,'GBPJPY',*args[1:]))

    @patch.dict(os.environ, {'TRADEFLOW_MT5_UTC_HOURS':'2'})
    @patch('pathlib.Path.read_text',return_value='{"2026-12":["EURUSD 15-19"]}')
    def test_policy(self, read):
        now = datetime(2026,12,9,13,1,tzinfo=timezone.utc)
        review = {'mt5_bar':now.timestamp()+7200-960}
        self.assertTrue(allows_entry('policy','swing','EURUSD',review,now))
        self.assertFalse(allows_entry('policy','intraday','EURUSD',review,now))
        self.assertFalse(allows_entry('policy','swing','EURUSD',review,now+timedelta(minutes=15)))
        self.assertFalse(allows_entry('policy','swing','EURUSD',{},now))
        read.return_value = '{}'
        self.assertFalse(allows_entry('policy','swing','EURUSD',review,now))

    @patch.dict(os.environ, {'TRADEFLOW_MT5_UTC_HOURS':'2'})
    @patch('pathlib.Path.read_text',return_value='{"2026-12":["EURUSD 15-19","USDCAD 15-19","GBPJPY 15-19","EURUSD 12-15"]}')
    def test_trial_limits(self, read):
        for hour, pair, expected in [(14,'EURUSD',False),(15,'EURUSD',True),(18,'USDCAD',True),
                                     (19,'USDCAD',False),(16,'GBPJPY',False)]:
            now = datetime(2026,12,9,hour-2,1,tzinfo=timezone.utc)
            self.assertEqual(allows_entry('policy','swing',pair,{'mt5_bar':now.timestamp()+6240},now),expected)
