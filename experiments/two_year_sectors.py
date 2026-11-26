"""Build dated Shenwan level-1 industries and disclosed-share market capitalizations."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile

import duckdb
import pandas as pd

START = '2024-08-01'
END = '2026-11-19'
SOURCE_END = '2026-10-22'
SECTORS_URL = ('https://huggingface.co/datasets/kinokokkaa/ashare-shsz-market-data/resolve/'
               'b6743cfbd45a92fa17c55e542c9a028688d4ecd1/data/sources/shenwan_industry.zip')
SECTORS_SHA = '6ffbbb601c3be02fe5e069b4e98dba73196cd2ca6762d71068e3719765c2e8d8'
SHARES_URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'


def raw_shares(directory, codes):
    def collect(group):
        symbols = ','.join(f'"{code}"' for code in group)
        params = dict(reportName='RPT_F10_EH_EQUITY',
                      columns='SECUCODE,SECURITY_CODE,END_DATE,NOTICE_DATE,TOTAL_SHARES,CHANGE_REASON',
                      filter=f'(SECURITY_CODE in ({symbols}))(END_DATE<=\'{END}\')',
                      sortColumns='SECURITY_CODE,END_DATE,NOTICE_DATE', sortTypes='1,1,1', pageSize=500)
        page = 1
        records, sources = [], {}
        while True:
            path = directory / f'shares-{group[0]}-{group[-1]}-{page}.json'
            if not path.exists():
                url = SHARES_URL + '?' + urlencode(dict(params, pageNumber=page))
                for attempt in range(4):
                    try:
                        with urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=40) as response:
                            body = response.read()
                        if not json.loads(body).get('success'):
                            raise ValueError(body[:240])
                        path.write_bytes(body)
                        break
                    except (OSError, ValueError):
                        if attempt == 3:
                            raise
                        time.sleep(2 ** attempt)
            payload = path.read_bytes()
            sources[path.name] = hashlib.sha256(payload).hexdigest()
            result = json.loads(payload)['result']
            records.extend(result['data'])
            if page >= result['pages']:
                if not {r['SECURITY_CODE'] for r in records} <= set(group) or len(records) != result['count']:
                    raise ValueError(f'Pagination mismatch for {group[0]}')
                return records, sources
            page += 1
    with ThreadPoolExecutor(max_workers=5) as pool:
        batches = list(pool.map(collect, [codes[i:i + 8] for i in range(0, len(codes), 8)]))
    return pd.DataFrame([row for records, _ in batches for row in records]), {
        name: digest for _, sources in batches for name, digest in sources.items()
    }


def share_events(raw):
    # Only SH/SZ A-share security lines. Notice dates lack publication times.
    data = raw[raw.SECUCODE.str.endswith(('.SH', '.SZ'))].dropna(
        subset=['END_DATE', 'NOTICE_DATE', 'TOTAL_SHARES']).copy()
    data['effective'] = pd.to_datetime(data.END_DATE)
    data['notice'] = pd.to_datetime(data.NOTICE_DATE)
    data['ready'] = pd.concat([data.effective, data.notice + pd.Timedelta(days=1)], axis=1).max(axis=1)
    states = []
    for code, rows in data.groupby('SECURITY_CODE'):
        current_key = None
        for ready, updates in rows.sort_values('ready').groupby('ready', sort=True):
            last = updates.sort_values(['effective', 'notice']).iloc[-1]
            key = (last.effective, last.notice)
            if current_key is not None and key < current_key:
                continue
            relevant = updates[updates.effective.eq(key[0]) & updates.notice.eq(key[1])]
            shares = relevant.TOTAL_SHARES.unique()
            quantity = float(shares[0]) if len(shares) == 1 and shares[0] > 0 else float('nan')
            states.append((code, ready, key[0], key[1], quantity))
            current_key = key
    return pd.DataFrame(states, columns=['stock_code','share_available_date','share_effective_date',
                                         'share_notice_date','total_shares'])


def industry_events(path, codes):
    if hashlib.sha256(path.read_bytes()).hexdigest() != SECTORS_SHA:
        raise ValueError('Incorrect historical industry archive')
    names = ['2024-08/industry_baseline', 'industry_changes', 'industry_catalog', 'industry_latest']
    with ZipFile(path) as archive, tempfile.TemporaryDirectory() as td, duckdb.connect() as con:
        tables = []
        for name in names:
            tmp = Path(td) / 'extract.parquet'
            tmp.write_bytes(archive.read(f'shenwan_industry/{name}.parquet'))
            tables.append(con.read_parquet(str(tmp)).filter('level=1').df())
    initial, changes, catalog, latest = tables
    for table in [initial, changes, latest]:
        table['stock_code'] = table.symbol.str[:6].replace({'300114': '302132'})
    initial = initial[initial.stock_code.isin(codes)].copy()
    updates = changes[changes.stock_code.isin(codes) & changes.date.ge(START)]
    if initial.stock_code.duplicated().any():
        raise ValueError('Multiple initial industry assignments')
    state = initial.set_index('stock_code').industry_code.to_dict()
    events = list(initial[['stock_code','date','industry_code']].itertuples(index=False, name=None))
    for (day, code), group in updates.groupby(['date', 'stock_code'], sort=True):
        removed = group[group.action.eq('REMOVE')].industry_code.tolist()
        added = group[group.action.eq('ADD')].industry_code.tolist()
        if len(removed) > 1 or len(added) > 1 or (removed and removed[0] != state.get(code)):
            raise ValueError(f'Ambiguous industry change {code} {day}')
        if removed:
            state.pop(code)
        if added:
            if code in state:
                raise ValueError(f'Conflicting industry change {code} {day}')
            state[code] = added[0]
        events.append((code, day, state.get(code)))
    final = latest[latest.stock_code.isin(codes)].set_index('stock_code').industry_code.to_dict()
    if state != final:
        raise ValueError('Industry event replay disagrees with vendor ending snapshot')
    labels = catalog[catalog.date.between(START, SOURCE_END)][['industry_code','industry_name']].drop_duplicates()
    if labels.industry_code.duplicated().any():
        raise ValueError('Industry names changed within the window')
    events = pd.DataFrame(events, columns=['stock_code','industry_effective_date','industry_code'])
    events['industry'] = events.industry_code.map(labels.set_index('industry_code').industry_name)
    return events


def build(parent, output):
    archive = output / 'sector-sources'
    archive.mkdir(exist_ok=True, parents=True)
    industry_zip = archive / 'shenwan_industry.zip'
    if not industry_zip.exists():
        with urlopen(SECTORS_URL, timeout=60) as response:
            industry_zip.write_bytes(response.read())
    with duckdb.connect(str(parent / 'market.duckdb'), read_only=True) as db:
        codes = db.execute('SELECT DISTINCT stock_code FROM csi500_intervals WHERE '
                           'valid_from <= ? AND valid_to >= ? ORDER BY stock_code', [END, START]).df().stock_code.tolist()
        # AVIC Airborne Systems' predecessor security key is retained in the
        # index archive; quote and share feeds retrospectively use the successor code.
        codes = sorted({'302132' if code == '300114' else code for code in codes})
        quotes = db.read_parquet(str(output / 'quotes.parquet'))
        grid = db.execute("""WITH grid AS (
                            SELECT date,unnest(?) AS stock_code FROM trading_calendar WHERE date BETWEEN ? AND ?
                           ) SELECT g.date,g.stock_code,q.close FROM grid g LEFT JOIN quotes q USING(date,stock_code)
                           ORDER BY g.date,g.stock_code""", [codes, START, END]).df()
    industries = industry_events(industry_zip, codes)
    raw, source_hashes = raw_shares(archive, codes)
    shares = share_events(raw)
    grid.date = grid.date.astype('datetime64[ns]')
    for right, date in [(industries,'industry_effective_date'),(shares,'share_available_date')]:
        right[date] = right[date].astype('datetime64[ns]')
        grid = pd.merge_asof(grid, right.sort_values(date), left_on='date', right_on=date, by='stock_code')
    grid['sector_archive_ended'] = grid.date.gt(SOURCE_END)
    grid['market_cap'] = grid.close * grid.total_shares
    if grid[['date','stock_code']].duplicated().any():
        raise ValueError('Duplicate date/code rows')
    with duckdb.connect() as db:
        db.register('sectors', grid.drop(columns='close'))
        db.table('sectors').to_parquet(str(output / 'sectors.parquet'))
    source_hashes[industry_zip.name] = SECTORS_SHA
    (output / 'sector-receipt.json').write_text(json.dumps({
        'industry_archive_url': SECTORS_URL, 'share_report_endpoint': SHARES_URL,
        'share_report': 'RPT_F10_EH_EQUITY', 'parent_snapshot': parent.name,
        'window': [START, END], 'source_industry_through': SOURCE_END,
        'quotes_sha256': hashlib.sha256((output / 'quotes.parquet').read_bytes()).hexdigest(),
        'symbols': len(codes), 'rows': len(grid), 'sha256': source_hashes}, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('parent', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.parent, args.output)
