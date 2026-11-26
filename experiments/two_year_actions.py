"""Build an implemented dividend and bonus-share register from archived Eastmoney responses."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
import gzip
import hashlib
import json
import re
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import duckdb
import pandas as pd

from .two_year_share_notices import issuer_share_dates

DATACENTER = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
F10 = 'https://emweb.securities.eastmoney.com/PC_HSF10/BonusFinancing/PageAjax'
FIRST, LAST = date(2024, 8, 1), date(2026, 11, 19)


def download(cache, filename, url, accept, *, parser=json.loads):
    path = cache / filename
    for trial in range(4):
        try:
            if path.exists():
                payload = path.read_bytes()
            else:
                with urlopen(Request(url, headers={'User-Agent':'Mozilla/5.0'}), timeout=30) as source:
                    payload = source.read()
            rows = parser(gzip.decompress(payload) if payload.startswith(b'\x1f\x8b') else payload)
            if not accept(rows):
                raise ValueError(str(rows)[:150])
            if not path.exists():
                path.write_bytes(payload)
            return rows, {'file':filename, 'url':url, 'sha256':hashlib.sha256(payload).hexdigest()}
        except (ValueError, OSError):
            if trial == 3:
                raise
            time.sleep(trial + 1)


def fetch_month(cache, bounds):
    start, end = bounds
    rows, receipts = [], []
    page = 1
    while True:
        params = dict(reportName='RPT_SHAREBONUS_DET', columns='ALL', pageNumber=page, pageSize=500,
                      sortColumns='EX_DIVIDEND_DATE,SECURITY_CODE,REPORT_DATE', sortTypes='1,1,1',
                      source='WEB', client='WEB',
                      filter=f"(EX_DIVIDEND_DATE>='{start}')(EX_DIVIDEND_DATE<='{end}')")
        response, receipt = download(cache, f'bonus-{start}-{page}.json', DATACENTER+'?'+urlencode(params),
                                     lambda r: r.get('success') or r.get('code') == 9201)
        receipts.append(receipt)
        result = response['result']
        if not result:
            break
        rows.extend(result['data'])
        if page == result['pages']:
            if len(rows) != result['count']:
                raise ValueError(f"Incomplete month {start}: {len(rows)} of {result['count']}")
            break
        page += 1
    return rows, receipts


def fetch_security(cache, code):
    exch = 'SH' if code.startswith('6') else 'SZ'
    response, receipt = download(cache, f'f10-{code}.json', F10+'?'+urlencode({'code':exch+code}),
                                 lambda r: isinstance(r, dict) and ('fhyx' in r or 'lnfhrz' in r or r == {}))
    return response.get('fhyx') or [], receipt


def day(value):
    return str(value)[:10] if value else None


def per_share(v):
    return Decimal(str(v or 0)) / 10


def build(snapshot, out, workers):
    out.mkdir(parents=True, exist_ok=True)
    raw = out/'actions_raw'
    raw.mkdir(exist_ok=True)
    with duckdb.connect(str(snapshot/'market.duckdb'), read_only=True) as db:
        codes = set(row[0] for row in db.execute('SELECT DISTINCT stock_code FROM csi500_members WHERE date BETWEEN ? AND ?', [FIRST,LAST]).fetchall())
        historical = db.execute("SELECT * FROM dividends WHERE ex_date BETWEEN ? AND ? AND progress='实施'",
                                [str(FIRST),str(LAST)]).df()
    member_count = len(codes)
    aliases = {'300114': '302132'}
    codes.update(aliases.values())
    start = FIRST
    bounds = []
    while start <= LAST:
        end = min((start.replace(day=28) + timedelta(days=4)).replace(day=1)-timedelta(days=1), LAST)
        bounds.append((start, end))
        start=end+timedelta(days=1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        monthly = list(pool.map(lambda bound:fetch_month(raw,bound), bounds))
    bulk = [r for rows, _ in monthly for r in rows if r['SECURITY_CODE'] in codes]
    receipts = [rec for _, recs in monthly for rec in recs]
    target = sorted(codes)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        peers = list(pool.map(lambda code:fetch_security(raw,code), target))
    f10 = {}
    for rows, receipt in peers:
        receipts.append(receipt)
        for r in rows:
            if r['EX_DIVIDEND_DATE']:
                key = (r['SECURITY_CODE'], day(r['EX_DIVIDEND_DATE']))
                f10.setdefault(key, []).append(r)
    history = {(r.stock_code,day(r.ex_date)): r for r in historical.itertuples() if r.stock_code in codes}
    plan_keys = {}
    for r in bulk:
        key = (r['SECURITY_CODE'],day(r['EX_DIVIDEND_DATE']))
        plan_keys.setdefault(key,[]).append(r)
    # F10 also retains distributions missing in the cross-sectional list, including a second
    # payout on the same ex date. Only a fully parsed, implemented cash-only profile may supplement it.
    for key, rows in f10.items():
        if not str(FIRST) <= key[1] <= str(LAST):
            continue
        rows = [r for r in rows if r['ASSIGN_PROGRESS'] == '实施方案']
        existing = plan_keys.get(key, [])
        if len(existing) >= len(rows):
            continue
        matched = [Decimal(str(p['PRETAX_BONUS_RMB'] or 0)) for p in existing]
        for r in rows:
            match = re.fullmatch(r'10派([\d.]+)元',r['IMPL_PLAN_PROFILE'])
            if not match:
                raise ValueError(f'Unparsed additional F10 payout: {key} {r}')
            cash = Decimal(match.group(1))
            if cash in matched:
                matched.remove(cash)
                continue
            bulk.append(dict(r,REPORT_DATE=None, PRETAX_BONUS_RMB=str(cash),
                             BONUS_RATIO=None, IT_RATIO=None, BONUS_IT_RATIO=None,
                             ASSIGN_PROGRESS='实施分配', supplementary=True))
        if matched:
            raise ValueError(f'Inconsistent same-day plan descriptions for {key}')
    events = []
    for r in bulk:
        code, ex = r['SECURITY_CODE'], day(r['EX_DIVIDEND_DATE'])
        if r['ASSIGN_PROGRESS'] != '实施分配':
            raise ValueError(f'Unexpected non-final plan {code} {ex}')
        cash = per_share(r['PRETAX_BONUS_RMB'])
        bonus = per_share(r['BONUS_RATIO']) + per_share(r['IT_RATIO'])
        if r['BONUS_IT_RATIO'] is not None and abs(bonus - per_share(r['BONUS_IT_RATIO'])) > Decimal('0.0001'):
            raise ValueError(f'Share ratio mismatch {code} {ex}')
        same = [p for p in f10.get((code,ex),[]) if day(p['EQUITY_RECORD_DATE']) == day(r['EQUITY_RECORD_DATE'])
                and p['ASSIGN_PROGRESS'] == '实施方案']
        # Plans sharing a record/ex date may share a payment date. Ambiguous dates stay missing.
        pays = {day(p['PAY_CASH_DATE']) for p in same if p['PAY_CASH_DATE']}
        pay = pays.pop() if len(pays)==1 else None
        prior = history.get((code,ex))
        parent_match = None if prior is None else (
            abs(float(cash) - float(prior.cash_dividend or 0)/10) < 1e-6
            and abs(float(bonus) - (float(prior.bonus_shares or 0)+float(prior.transfer_shares or 0))/10) < 1e-6)
        events.append(dict(stock_code=code,date=ex,record_date=day(r['EQUITY_RECORD_DATE']),pay_date=pay,
            cash_per_share=float(cash),bonus_ratio=float(bonus),bonus_shares_per_share=float(per_share(r['BONUS_RATIO'])),
            transfer_shares_per_share=float(per_share(r['IT_RATIO'])),notice_date=day(r['NOTICE_DATE']),report_date=day(r['REPORT_DATE']),
            action_source='Eastmoney F10' if r.get('supplementary') else 'Eastmoney RPT_SHAREBONUS_DET',payment_source='Eastmoney F10' if pay else None,
            pay_status=('reported' if pay else 'missing') if cash>0 else 'no_cash',
            parent_rate_match=parent_match, plan=r['IMPL_PLAN_PROFILE']))
    for event in events:
        event['source_stock_code'] = event['stock_code']
        event['stock_code'] = aliases.get(event['stock_code'], event['stock_code'])
    result = pd.DataFrame(events).sort_values(['date','stock_code','report_date'])
    if result.empty or (result.cash_per_share.lt(0) | result.bonus_ratio.lt(0)).any():
        raise ValueError('Invalid distribution amounts')
    if (result.pay_date.notna() & (result.pay_date < result.date)).any():
        raise ValueError('Payment before ex date')
    for col in ('date','record_date','pay_date','notice_date','report_date'):
        result[col] = pd.to_datetime(result[col])
    result.to_csv(out/'actions_plans.csv',index=False)
    # Two reporting periods may distribute together. Create exactly one ledger row per ex date.
    grouped = []
    for _, plans in result.groupby(['date','stock_code'], sort=False):
        row = plans.iloc[0].to_dict()
        row['plan_count'] = len(plans)
        if len(plans) > 1:
            if plans.report_date.duplicated().any() or plans.record_date.nunique(dropna=False) != 1:
                raise ValueError('Unresolved duplicate distribution')
            for field in ('cash_per_share','bonus_ratio','bonus_shares_per_share','transfer_shares_per_share'):
                row[field] = plans[field].sum()
            row['plan'] = ' | '.join(plans.plan)
            row['action_source'] = ' + '.join(plans.action_source.unique())
            row['parent_rate_match'] = None
            row['notice_date'] = plans.notice_date.max()
            row['report_date'] = None
            if plans.pay_date.nunique(dropna=False) != 1:
                row['pay_date'], row['pay_status'], row['payment_source'] = None, 'multiple_or_missing', None
        grouped.append(row)
    result = pd.DataFrame(grouped)
    listing, evidence_receipts = issuer_share_dates(result, raw, workers)
    receipts.extend(evidence_receipts)
    for field in ('share_listing_date','share_credit_date','share_date_status','listing_source','listing_source_page','listing_evidence'):
        result[field] = [listing.get((r.stock_code,r.date),{}).get(field) for r in result.itertuples()]
    result['share_listing_date'] = pd.to_datetime(result.share_listing_date)
    result['share_credit_date'] = pd.to_datetime(result.share_credit_date)
    # Some issuers disclose only the credited date. Use the explicit provider listing field if present.
    for idx,row in result[result.share_credit_date.notna()].iterrows():
        url=f'https://vip.stock.finance.sina.com.cn/corp/go.php/vISSUE_ShareBonus/stockid/{row.stock_code}.phtml'
        def listing_rows(payload):
            html=payload.decode('gb18030', errors='replace')
            if '红股上市日' not in html:
                raise ValueError('Wrong share distribution table')
            return [[re.sub('<[^>]+>','',c).strip() for c in re.findall('<td[^>]*>(.*?)</td>',r,flags=re.I|re.S)]
                    for r in re.findall('<tr[^>]*>(.*?)</tr>',html,flags=re.I|re.S)]
        rows,receipt=download(raw,f'sina-{row.stock_code}.html',url,lambda x:bool(x),parser=listing_rows)
        receipts.append(receipt)
        for cells in rows:
            if (len(cells)==9 and cells[4]=='实施' and cells[5:7]==[day(row.date),day(row.record_date)]
                    and re.fullmatch(r'\d{4}-\d{2}-\d{2}',cells[7])
                    and abs(float(per_share(cells[1])+per_share(cells[2])) - row.bonus_ratio)<1e-6):
                result.loc[idx,'share_listing_date']=pd.Timestamp(cells[7])
                result.loc[idx,'share_date_status']='issuer_credit_and_sina_listing'
                result.loc[idx,'listing_evidence']+=' | 新浪: '+cells[7]+' '+url
                break
    with duckdb.connect() as db:
        db.register('events',result)
        db.table('events').write_parquet(str(out/'actions.parquet'),compression='zstd')
    result.to_csv(out/'actions.csv',index=False)
    parent_only=set(history)-set(zip(result.stock_code, result.date.dt.strftime('%Y-%m-%d')))
    summary = {'collected_at': datetime.now(timezone.utc).isoformat(),'window':[str(FIRST),str(LAST)],
        'member_union':member_count,'queried_codes':len(codes),'aliases':aliases,'dividend_payers':result.stock_code.nunique(),'events':len(result),
        'cash_events_without_pay_date':int(((result.cash_per_share>0)&result.pay_date.isna()).sum()),
        'share_events':int((result.bonus_ratio>0).sum()),
        'share_events_without_listing_date':int(((result.bonus_ratio>0)&result.share_listing_date.isna()).sum()),'parent_only':sorted(parent_only),
        'parent_mismatches':int(result.parent_rate_match.eq(False).sum()),
        'same_security_ex_date_duplicates':int(result.duplicated(['stock_code','date'],False).sum()),
        'inputs':receipts}
    (out/'actions_manifest.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False))
    print({k:v for k,v in summary.items() if k not in ('inputs','parent_only')},'parent_only',len(parent_only))


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('snapshot',type=Path)
    cli.add_argument('output',type=Path)
    cli.add_argument('--workers',type=int,default=8)
    a=cli.parse_args()
    build(a.snapshot,a.output,a.workers)
