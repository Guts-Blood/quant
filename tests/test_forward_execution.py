from datetime import date
import unittest

import pandas as pd

from experiments.forward_execution import event_terms, settlement_scope


class DailySettlementScopeTests(unittest.TestCase):
    def test_new_passive_member_does_not_block_book(self):
        rows = pd.DataFrame([('600001', True, ''), ('600002', False, 'missing_prior_day')],
                            columns=['stock_code','execution_ok','execution_issue'])
        passive = settlement_scope(rows, {'600001'})
        self.assertTrue(passive['complete'])
        self.assertFalse(passive['market_complete'])
        self.assertEqual(len(passive['row_issues']),1)
        self.assertFalse(settlement_scope(rows, {'600002'})['complete'])
        self.assertTrue(settlement_scope(rows, set())['complete'])
        with self.assertRaises(ValueError):
            settlement_scope(rows, {'600003'})

    def test_cash_and_share_plan_same_day(self):
        reports=[{'EX_DIVIDEND_DATE':'2026-11-26','ASSIGN_PROGRESS':'实施方案','IMPL_PLAN_PROFILE':v,
                  'EQUITY_RECORD_DATE':'2026-11-25','PAY_CASH_DATE':'2026-11-26','NOTICE_DATE':'2026-11-19'}
                 for v in ('10派0.5元','10转增1股派2.5元')]
        cross=[{'ASSIGN_PROGRESS':'实施分配','PRETAX_BONUS_RMB':2.5,'BONUS_RATIO':None,'IT_RATIO':1}]
        result=event_terms(cross,reports,date(2026,11,26))
        self.assertEqual(result['cash_per_share'],.3)
        self.assertEqual(result['bonus_ratio'],.1)
        inconsistent=[dict(cross[0],PRETAX_BONUS_RMB=2.0)]
        with self.assertRaises(ValueError):
            event_terms(inconsistent,reports,date(2026,11,26))
