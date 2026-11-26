"""Recover issuer 603056's missing E/P input while it belonged to the two-year universe."""
import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

import duckdb
import numpy as np
import pandas as pd

# Issuer PDFs, actual disclosure dates (day precision), source PDF pages, yuan.
# Net income attributable to ordinary shareholders, under consolidated accounting.
FILINGS = [
    ('AN202404261631393003', '12d0b1f1f33f6420abc87d9d1aafe5c2fc5946d4ab564ab24e0c01627123e56d',
     '2024-04-27', 10, ['745715721.81']),
    ('AN202410301640602450', '09dad60fe47a210c366141515b82171a880888f239c7e93e43e4de03ec9d32ef',
     '2024-10-31', 2, ['517073374.72', '471328988.24']),
    ('AN202504241661714205', 'b9c82f178bb6936503b5bd6abe9299c470f36396b339b77dae9fdb6299338c8c',
     '2025-04-25', 10, ['860603601.89']),
    ('AN202504241661714199', '27bb5a033dea97f53eddf425dc5a464ce6ea59f7a136a81739c67d18e1e349ba',
     '2025-04-25', 1, ['-68376050.61', '92791928.12']),
]


def build(parent, output):
    source = output / 'deppon-sources'
    source.mkdir(exist_ok=True)
    for key, sha, _, _, _ in FILINGS:
        path = source / f'{key}.pdf'
        if not path.exists():
            with urlopen(f'https://pdf.dfcfw.com/pdf/H2_{key}_1.pdf', timeout=60) as response:
                path.write_bytes(response.read())
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise ValueError(f'Changed issuer disclosure {key}')
    with duckdb.connect(str(parent / 'market.duckdb'), read_only=True) as con:
        sectors = con.read_parquet(str(output / 'sectors.parquet'))
        panel = con.sql("""SELECT m.date,m.stock_code,s.market_cap
            FROM csi500_members m JOIN sectors s USING(date,stock_code)
            WHERE m.stock_code='603056' AND m.date BETWEEN '2024-11-19' AND '2026-11-18'
            ORDER BY m.date""").df()
    if panel.empty or panel.date.max() >= pd.Timestamp('2025-08-15'):
        raise ValueError('Recheck filing timing for the membership window')
    panel['ttm_net_income'] = np.nan
    panel['source'] = ''
    for annual, interim in [(FILINGS[0], FILINGS[1]), (FILINGS[2], FILINGS[3])]:
        ttm = Decimal(annual[4][0]) + Decimal(interim[4][0]) - Decimal(interim[4][1])
        visible = panel.date.gt(max(pd.Timestamp(annual[2]), pd.Timestamp(interim[2])))
        panel.loc[visible, 'ttm_net_income'] = float(ttm)
        panel.loc[visible, 'source'] = f'{annual[0]}+{interim[0]}'
    panel['pe_ttm'] = panel.market_cap / panel.ttm_net_income
    if panel.pe_ttm.isna().any():
        raise ValueError('Missing TTM valuation')
    con = duckdb.connect()
    con.register('results', panel)
    con.table('results').to_parquet(str(output / 'deppon-pe.parquet'))
    (source / 'filings.json').write_text(json.dumps(FILINGS, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('parent', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.parent, args.output)
