"""Prepare real reference-price bars and the CSI 500 total-return benchmark for the extended replay."""

import argparse
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.request import Request, urlopen

import duckdb
import numpy as np
import pandas as pd

START = '2024-08-01'
END = '2026-11-19'
PARENT_SHA = 'cea41d9f9024784f37577862e555cb98df95ee8f2d97d73c56f2491cf946135c'
QUOTE_COMMIT = '0025c1e4f94b3603f1ba763d06ee1462595cc3f6'
BENCH_URL = ('https://www.csindex.com.cn/csindex-home/perf/index-perf'
             '?indexCode=H00905&startDate=20240725&endDate=20261119')
CDR_URL = ('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get'
           '?param=sh689009,day,2024-07-25,2026-11-19,800,')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def raw_json(path, url):
    if not path.exists():
        body = urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=50).read()
        json.loads(body)
        path.write_bytes(body)
    return json.loads(path.read_bytes())


def observation_digest(records):
    return hashlib.sha256(json.dumps(records, ensure_ascii=True, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def cdr_rows(source, parent, calendar):
    """The BaoStock feed omits the Shanghai CDR. Validate raw quotes against the parent."""
    observations = source['data']['sh689009']['day']
    raw = []
    previous = None
    for date, opening, closing, high, low, volume, *notes in observations:
        day = pd.Timestamp(date)
        cash = Decimal(0)
        if notes:
            event, = notes
            if event['cqr'] != date or event['FHcontent'] != '10派'+event['fh_sh']+'元':
                raise ValueError(f'Unrecognized CDR corporate action: {date} {event}')
            cash = Decimal(event['fh_sh']) / 10
        if previous is not None and START <= date <= END:
            reference = (previous - cash).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            raw.append([day, float(opening), float(high), float(low), float(closing), float(volume), float(reference)])
        previous = Decimal(closing)
    obs = pd.DataFrame(raw, columns=['date','open','high','low','close','volume','preclose'])
    panel = parent.execute("""
        SELECT d.date,d.stock_code,d.open,d.high,d.low,d.close,d.volume,d.amount,v.is_st
        FROM daily d JOIN valuation v USING(date,stock_code)
        WHERE d.stock_code='689009' AND d.date BETWEEN ? AND ? ORDER BY d.date
    """,[START,END]).df()
    joined = panel.merge(obs, on='date', how='outer', suffixes=('', '_independent'), validate='one_to_one')
    if not joined.date.tolist() == calendar or joined.isna().any().any():
        raise ValueError('Incomplete CDR quote cross-check')
    for field in ('open','high','low','close','volume'):
        if not np.allclose(joined[field],joined[field+'_independent'],rtol=0,atol=.0001):
            raise ValueError(f'CDR raw quote differs: {field}')
    joined['tradable'] = (joined.volume > 0) & (joined.amount > 0)
    joined['source'] = 'Tencent+parent_cash_reference'
    return joined[panel.columns.tolist()+['preclose','tradable','source']]


def run(quote_repo, parent_dir, out):
    out.mkdir(parents=True, exist_ok=True)
    if sha(parent_dir/'manifest.json') != PARENT_SHA:
        raise ValueError('Wrong parent snapshot')
    head = subprocess.check_output(['git','-C',str(quote_repo),'rev-parse','HEAD'],text=True).strip()
    if head != QUOTE_COMMIT:
        raise ValueError('Wrong BaoStock upstream commit')
    index_raw = raw_json(out/'h00905.json', BENCH_URL)
    cdr_source = raw_json(out/'cdr-raw.json', CDR_URL)
    observations = cdr_source['data']['sh689009']['day']
    levels = [(r['tradeDate'],r['close']) for r in index_raw['data']]
    if observation_digest(observations) != '0e24493a3308823534cdaf2325ad3b2d193cdd3aa676ea14f6e591d7e0de928c':
        raise ValueError('CDR historical observations differ from the research version')
    if observation_digest(levels) != 'c56bc7198af89920f2f3d5f7c535e1beab674a74d41a48a716dd6b7be4536321':
        raise ValueError('H00905 historical close levels differ from the research version')
    with duckdb.connect(str(parent_dir/'market.duckdb'), read_only=True) as parent:
        calendar = pd.to_datetime(parent.execute(
            'SELECT date FROM trading_calendar WHERE date BETWEEN ? AND ? ORDER BY date',
            [START,END]).df().date).to_list()
        codes = parent.execute('SELECT DISTINCT stock_code FROM csi500_members WHERE date BETWEEN ? AND ?',
                               [START,END]).df()
        roster = parent.execute('SELECT date,stock_code FROM csi500_members WHERE date BETWEEN ? AND ?',
                                [START,END]).df()
        # The index intervals retain 300114 until deletion while the valuation history
        # uses the new ticker retroactively. Both represent the same shareholding.
        roster['stock_code'] = roster.stock_code.replace({'300114':'302132'})
        codes = pd.DataFrame({'stock_code':sorted(set(codes.stock_code) | {'302132'})})
        cdr = cdr_rows(cdr_source, parent, calendar)
    files, supported = [], []
    for day in calendar:
        stem = day.strftime('%Y-%m-%d')
        path = quote_repo/f'data/v5/daily/{day.year}/{stem}.parquet'
        audit = json.loads((quote_repo/f'data/v5/quality/{stem}.json').read_bytes())
        if (audit['date'] != stem or audit['status'] != 'complete' or
                not audit['source_universe_complete'] or audit['sha256'] != sha(path)):
            raise ValueError(f'Invalid upstream audit for {stem}')
        files.append(str(path))
        supported.append({'date':stem,'rows':audit['rows'],'sha256':audit['sha256']})
    with duckdb.connect() as db:
        db.register('wanted', codes)
        raw = db.execute("""
            SELECT CAST(date AS DATE) AS date,symbol AS stock_code,open,high,low,close,volume,amount,
                   is_st::BOOLEAN AS is_st,preclose,trade_status::BOOLEAN AS tradable,'BaoStock' AS source
            FROM read_parquet(?) WHERE symbol IN (SELECT stock_code FROM wanted) AND adjustflag=3
        """,[files]).df()
        raw = pd.concat([raw,cdr],ignore_index=True).sort_values(['stock_code','date'])
        raw['quote_symbol'] = raw.stock_code
        raw = raw[~((raw.stock_code.eq('300114') & raw.date.ge('2025-02-17')) |
                    (raw.stock_code.eq('302132') & raw.date.lt('2025-02-17')))].copy()
        raw['stock_code'] = raw.stock_code.replace({'300114':'302132'})
        if raw.duplicated(['date','stock_code']).any():
            raise ValueError('Duplicate stock quotes')
        raw['date'] = pd.to_datetime(raw.date)
        raw['prior_close'] = raw.groupby('stock_code').close.shift()
        raw['reference_changed'] = raw.preclose.sub(raw.prior_close).abs().gt(.005)
        raw['adj_return'] = raw.close.div(raw.preclose).sub(1).where(raw.preclose.gt(0))
        raw.loc[~raw.tradable,['volume','amount']]=0
        if ((raw.tradable) & ((raw.volume<=0) | (raw.amount<=0))).any():
            raise ValueError('Tradable row without volume')
        # Regular-board limits, with any unverified/no-limit day left unclassified.
        # The Shanghai/Shenzhen main-board ST band widened on 2026-07-06.
        growth = raw.stock_code.str.startswith(('30','68'))
        regular = raw.stock_code.str.startswith(('60','00','30','68'))
        bp = np.where(growth,20,np.where(raw.is_st & (raw.date < '2026-07-06'),5,10))
        cents = np.rint(raw.preclose * 100)
        raw['limit_up'] = np.floor((cents*(100+bp)+50)/100)/100
        raw['limit_down'] = np.floor((cents*(100-bp)+50)/100)/100
        # Insufficient evidence for first listing/relisting days and out-of-band prints.
        count = raw.groupby('stock_code').cumcount()
        established = (raw.groupby('stock_code').date.transform('min').eq(pd.Timestamp(START)) | count.ge(5))
        raw['band_supported'] = (regular & established & (raw.preclose>0) & (raw.low>=raw.limit_down-.00001)
                                 & (raw.high<=raw.limit_up+.00001))
        raw.loc[~raw.band_supported,['limit_up','limit_down']] = np.nan
        raw = raw.sort_values(['date','stock_code'])
        if raw[['open','high','low','close','preclose']].isna().any().any():
            raise ValueError('Missing held-security price or ex-rights reference')
        db.register('raw_bars',raw)
        db.execute('COPY raw_bars TO ? (FORMAT PARQUET)',[str(out/'quotes.parquet')])
        index = pd.DataFrame(index_raw['data'])
        if set(index.indexCode) != {'H00905'} or index.tradeDate.duplicated().any():
            raise ValueError('Invalid benchmark source')
        index['date']=pd.to_datetime(index.tradeDate,format='%Y%m%d')
        index=index.sort_values('date')
        index['return']=index.close.pct_change(fill_method=None)
        index = index[index.date.between(START, END)].rename(columns={'indexCode':'index_code'})[['date','close','return','index_code']]
        if index.date.tolist()!=calendar or not np.isfinite(index['return']).all() or index.close.le(0).any():
            raise ValueError('Benchmark/calendar mismatch')
        db.register('levels',index)
        db.execute('COPY levels TO ? (FORMAT PARQUET)',[str(out/'benchmark.parquet')])
    with duckdb.connect(str(parent_dir/'market.duckdb'), read_only=True) as parent:
        parent.register('checked_quotes',raw)
        checked, mismatches = parent.execute('''
            SELECT count(d.close), count_if(abs(d.close-q.close)>.005 OR abs(d.volume-q.volume)>.01)
            FROM checked_quotes q JOIN daily d USING(date,stock_code)
        ''').fetchone()
        if mismatches:
            raise ValueError('Upstream daily bars disagree on close or share volume')
    coverage = roster.merge(raw,how='left',on=['date','stock_code'],validate='one_to_one',indicator=True)
    coverage['received']=coverage['_merge'].eq('both')
    coverage['unsupported_member_band']=coverage.received & coverage['band_supported'].eq(False)
    coverage['suspended']=coverage.received & coverage.tradable.eq(False)
    coverage['changed_reference']=coverage.reference_changed.eq(True)
    daily = coverage.groupby('date').agg(expected=('stock_code','size'),received=('received','sum'),
                suspended=('suspended','sum'),unsupported_band=('unsupported_member_band','sum'),
                changed_reference=('changed_reference','sum'))
    if not daily.expected.eq(500).all() or not daily.received.eq(daily.expected).all():
        raise ValueError('Incomplete CSI 500 historical quote coverage')
    daily.to_csv(out/'quotes-daily-coverage.csv')
    gaps = coverage.loc[(~coverage.received)|coverage.unsupported_member_band,
                        ['date','stock_code','received','tradable','preclose','band_supported','high','low']]
    gaps.to_csv(out/'quotes-gaps.csv',index=False)
    report = {'quote_repo':'https://github.com/yangyangzhao0211/ashare-daily','quote_commit':head,
              'ticker_change':'https://disc.static.szse.cn/disc/disk03/finalpage/2025-02-15/cedb693a-f5ee-4463-9682-ea33d406b569.PDF',
              'risk_band_change':'https://www.csrc.gov.cn/shanghai/c105566/c7643909/content.shtml',
              'start':START,'end':END,'sessions':len(calendar),'unique_ever_members':roster.stock_code.nunique(),'rows':len(raw),
              'overlap_parent_close_checked':checked,'member_days':daily.sum().to_dict(),'benchmark_url':BENCH_URL,'cdr_url':CDR_URL,
              'files':{name:sha(out/name) for name in ('h00905.json','cdr-raw.json','quotes.parquet','benchmark.parquet')},
              'source_partitions':supported}
    (out/'quotes-sources.json').write_text(json.dumps(report,indent=2,default=int)+'\n')
    print({k:v for k,v in report.items() if k not in ('source_partitions','files')})


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('quote_repo','parent','out'):
        p.add_argument(arg,type=Path)
    a=p.parse_args()
    run(a.quote_repo,a.parent,a.out)
