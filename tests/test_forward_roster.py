import json
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

try:
    from experiments.forward_roster import capture_context, changes_from_sheet
    import openpyxl  # Required only for the official attachment fixture.
except ModuleNotFoundError as exc:
    raise unittest.SkipTest("Install market data and Excel readers for forward inputs") from exc


class ForwardRosterTest(unittest.TestCase):
    def test_regular_and_temporary_sheets_ignore_other_indices(self):
        out = BytesIO()
        with pd.ExcelWriter(out, engine='openpyxl') as writer:
            for sheet, stock in [('调入','002222'),('调出','600001')]:
                pd.DataFrame([['000905','中证500',stock,'名称'], ['000852','中证1000','000010','其他']],
                             columns=['指数代码','指数简称','证券代码','证券简称']).to_excel(writer,sheet_name=sheet,index=False)
        self.assertEqual(changes_from_sheet(out.getvalue()),({'600001'},{'002222':'名称'}))

    def test_prior_membership_changes_only_on_effective_session(self):
        start = {f'{code:06}': '名称' for code in range(1,501)}
        change = {'id':42,'published_on':'2026-11-20','effective_date':'2026-11-25',
                  'removed':['000500'],'added':{'999999':'新股'},'source_files':[]}
        def simulated_anchor(day, sources):
            if day<=date(2026,11,24):
                return date(2026,11,23), start.copy(), 'roster-source'
            return date(2026,11,24), start.copy(), 'roster-source'
        def fake_industry(members, day, sources):
            return pd.DataFrame({'stock_code':sorted(members),'industry':'行业','industry_source_date':str(day)}), {}
        with TemporaryDirectory() as folder, patch('experiments.forward_roster.anchor',side_effect=simulated_anchor), \
                patch('experiments.forward_roster.industry',side_effect=fake_industry), \
                patch('experiments.forward_roster.announced',side_effect=[([change],1),([],0)]):
            root=Path(folder)/'context'
            pre, first=capture_context('2026-11-24', root/'2026-11-24'/'first')
            self.assertEqual(first['pending_changes'],[change])
            self.assertNotIn('999999',set(pre.stock_code))
            post, second=capture_context('2026-11-25',root/'2026-11-25'/'second')
            self.assertIn('999999',set(post.stock_code))
            self.assertNotIn('000500',set(post.stock_code))
            self.assertEqual(second['prior_roster_check']['added'], ['999999'])
            self.assertFalse(second['pending_changes'])
