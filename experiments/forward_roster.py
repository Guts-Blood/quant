"""Archive an effective-date CSI 500 roster and last-observed first-level Shenwan labels."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import hashlib
import html
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile

import duckdb
import exchange_calendars as xcals
import pandas as pd

from .two_year_sectors import SECTORS_SHA, SECTORS_URL

ROOT = Path(__file__).resolve().parents[1]
CSI_XLS = 'https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/000905cons.xls'
NOTICE_LIST = 'https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementByVo'
NOTICE_DETAIL = 'https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementById?id={}&lang=cn'
SW_LIVE = 'https://www.swsresearch.com/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls'
EM_BOARD = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
CST = 'Asia/Shanghai'


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(body):
    return hashlib.sha256(body).hexdigest()


class Sources:
    def __init__(self, directory):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.files = {}

    def get(self, name, url, body=None, timeout=18):
        start = now()
        headers = {'User-Agent':'Mozilla/5.0'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        request = Request(url, data=None if body is None else json.dumps(body, ensure_ascii=False).encode(),
                          headers=headers)
        for attempt in range(2):
            try:
                with urlopen(request, timeout=timeout) as response:
                    blob = response.read()
                break
            except (OSError, TimeoutError):
                if attempt or url == SW_LIVE:
                    raise
                time.sleep(0.5)
        self.save(name, url, blob, start, body)
        return blob

    def save(self, name, url, blob, start, body=None):
        (self.directory / name).write_bytes(blob)
        self.files[name] = {'url': url, 'requested_at': start, 'collected_at': now(), 'sha256': digest(blob)}
        if body is not None:
            self.files[name]['request'] = body


def parse_roster(raw):
    frame = pd.read_excel(io.BytesIO(raw), dtype=str)
    if set(frame['指数代码 Index Code']) != {'000905'} or frame['日期Date'].nunique() != 1:
        raise ValueError('Unexpected index code or mixed CSI roster dates')
    roster_day = pd.to_datetime(frame.iloc[0]['日期Date'], format='%Y%m%d').date()
    roster = frame.set_index('成份券代码Constituent Code')['成份券名称Constituent Name'].to_dict()
    if len(frame) != len(roster) or len(roster) != 500 or not all(re.fullmatch(r'\d{6}', k) for k in roster):
        raise ValueError('CSI roster must contain exactly 500 distinct six-digit codes')
    return roster_day, roster


def anchor(day, src):
    raw = src.get('official-roster.xls', CSI_XLS)
    stamp, members = parse_roster(raw)
    if stamp <= day:
        return stamp, members, 'official-roster.xls'
    # Historical warmup: a later official roster must never be passed off as earlier membership.
    parent = ROOT / 'datasets/market/2026-11-25-v1'
    bundle, = list(parent.glob('reference-*-membership.zip'))
    with ZipFile(bundle) as z:
        old = z.read('latest-csi500.xls')
        stamp, members = parse_roster(old)
        if stamp <= day:
            src.save('archived-roster.xls', CSI_XLS, old, now())
            return stamp, members, 'archived-roster.xls'
    with duckdb.connect(str(parent/'market.duckdb'),read_only=True) as db:
        latest = db.execute('SELECT max(date) FROM csi500_members WHERE date<=?', [day]).fetchone()[0]
        codes = db.execute('SELECT stock_code FROM csi500_members WHERE date=? ORDER BY stock_code',[latest]).fetchall()
    if len(codes) != 500:
        raise ValueError(f'No historical roster for {day}')
    return latest, {c[0]:'' for c in codes}, '2026-11-25-v1 verified historical constituents'


def changes_from_sheet(raw):
    sheets = pd.read_excel(io.BytesIO(raw), sheet_name=None, header=None, dtype=str)
    removed, added = set(), {}
    for sheet, frame in sheets.items():
        frame = frame.fillna('').map(lambda v:str(v).strip())
        if frame.shape[1] < 4:
            continue
        rows = frame[frame.iloc[:,0].str.zfill(6).eq('000905') | frame.iloc[:,1].eq('中证500')]
        if rows.empty:
            continue
        if sheet in ('调出','调入'):
            for code, name in rows.iloc[:,2:4].itertuples(index=False, name=None):
                if sheet == '调入':
                    added[code.zfill(6)] = name
                else:
                    removed.add(code.zfill(6))
            continue
        first = frame.iloc[0].tolist()
        if '调出' not in first or '调入' not in first:
            raise ValueError('Unrecognized CSI 500 adjustment layout')
        o, i = first.index('调出'), first.index('调入')
        for row in rows.itertuples(index=False, name=None):
            for j in range(o, i, 2):
                if row[j].isdigit():
                    removed.add(row[j].zfill(6))
            for j in range(i,len(row)-1,2):
                if row[j].isdigit():
                    added[row[j].zfill(6)] = row[j+1]
    return removed, added


def changes_from_pdf(path):
    text = subprocess.check_output(['pdftotext','-layout',str(path),'-'],text=True)
    if not re.search(r'中证\s*500\s*指数样本调整名单', text):
        return set(), {}
    begin = re.split(r'中证\s*500\s*指数样本调整名单\s*[:：]',text,maxsplit=1)[1]
    table = re.split(r'\n\s*[^\n]{1,40}(?:样本调整名单|备选名单)\s*[:：]',begin,maxsplit=1)[0]
    if '调出' not in table or '调入' not in table or table.index('调出') > table.index('调入'):
        raise ValueError('Unrecognized CSI 500 PDF headers')
    removed, added = set(), {}
    for row in table.splitlines():
        m = re.match(r'^\s*(\d{6})\s+.+?\s+(\d{6})\s+(.+?)\s*$',row)
        if m:
            out, inc, name = m.groups()
            removed.add(out)
            added[inc] = name
    return removed, added


def periodic_summary(notice, flat):
    """Identify a dated press summary that can be corroborated by the formal sample list."""
    if notice.get('enclosureList') or not re.fullmatch(r'中证指数公司公布.+指数样本定期调整方案', notice['title']):
        return None
    timing = re.findall(r'定期调整方案将于(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日(?:收市后|收盘后)(?:正式)?生效', flat)
    samples = re.findall(r'中证500指数更换(\d+)只样本[，,]([^。；;]+?)等调入指数', flat)
    if len(timing) != 1 or len(samples) != 1:
        return None
    published = date.fromisoformat(notice['publishDate'])
    year, month, day = timing[0]
    close = date(int(year or published.year), int(month), int(day))
    if close < published:
        return None
    effective = xcals.get_calendar('XSHG').date_to_session(close + timedelta(days=1), direction='next')
    count, examples = samples[0]
    return (close, str(effective.date()), int(count), set(examples.split('、')))


def announced(day, source_day, src):
    """Validate every in-scope constituent notice, including interim notices omitting 500 from their titles."""
    cutoff = min(source_day, day) - timedelta(days=45)
    records = []
    for page in range(1,100):
        query = {'lang':'cn','startDate':str(cutoff),'endDate':str(day),'page':{'key':'','page':page,'rows':100},
                 'searchInput':''}
        response = json.loads(src.get(f'notices-{page}.json',NOTICE_LIST,query))
        if not response.get('success'):
            raise ValueError('CSI bulletin scan failed')
        records.extend(response['data'])
        if len(records) >= response['total']:
            break
    if len(records) != response['total'] or len(set(r['id'] for r in records)) != len(records):
        raise ValueError('Incomplete or duplicate CSI bulletin pages')
    events = []
    summaries = []
    for row in records:
        title = row['title']
        if '三板' in title or (row['theme'] != '指数调样' and ('规则' in title or '编制方案' in title)):
            continue
        if not (row['theme'] == '指数调样' or ('样本' in title and '调整' in title)):
            continue
        key = row['id']
        notice = json.loads(src.get(f'notice-{key}.json',NOTICE_DETAIL.format(key)))['data']
        body = html.unescape(re.sub('<[^>]*>','',notice['content']))
        flat = re.sub(r'\s+', '', body)
        # Known changes before the observed roster are already represented in that anchor.
        end_dates = re.findall(r'(20\d{2})年(\d{1,2})月(\d{1,2})日(?:收市后|收盘后|开市起|起|开市前|开盘起)生效',flat)
        when = [date(int(y),int(m),int(d)) for y,m,d in end_dates]
        if when and max(when) < source_day:
            continue
        affected = bool(re.search(r'中证500(?![一-龥]{0,6}(?:红利|低波))',flat) or '000905' in flat)
        summary = periodic_summary(notice, flat) if affected and row.get('noticeType') == 'news' else None
        if summary:
            close, effective, count, examples = summary
            if close >= source_day:
                summaries.append((key, notice['publishDate'], effective, count, examples))
            continue
        removed, added = set(), {}
        files = []
        for i, attachment in enumerate(notice.get('enclosureList', [])):
            suffix = Path(attachment['fileName']).suffix.lower()
            if suffix not in ('.xls','.xlsx','.pdf'):
                if affected:
                    raise ValueError(f'Unsupported attachment in CSI notice {key}')
                continue
            file = f'adjustment-{key}-{i}{suffix}'
            blob = src.get(file, quote(attachment['fileUrl'],safe=':/%'),timeout=30)
            files.append(file)
            sub_out, sub_in = changes_from_pdf(src.directory/file) if suffix=='.pdf' else changes_from_sheet(blob)
            removed.update(sub_out)
            added.update(sub_in)
        if not removed and not added:
            if affected:
                raise ValueError(f'CSI 500 notice {key} requires source review; no extractable changes')
            continue
        declared = re.search(r'中证500(?:指数)?(?:更换|调入)(\d+)只', flat)
        if declared and len(removed) != int(declared.group(1)):
            raise ValueError(f'CSI 500 attachment count disagrees with notice {key}')
        if len(when)!=1 or len(removed)!=len(added) or not removed.isdisjoint(added):
            raise ValueError(f'Ambiguous date or unmatched CSI 500 replacement in {key}')
        effective = when[0]
        after_close = bool(re.search(r'(?:收市后|收盘后)生效',flat))
        if after_close:
            cal = xcals.get_calendar('XSHG')
            effective = cal.date_to_session(effective+timedelta(days=1), direction='next').date()
        events.append({'id':key,'published_on':notice['publishDate'],'effective_date':str(effective),
                       'removed':sorted(removed),'added':dict(sorted(added.items())),'source_files':files})
    for key, published, effective, count, examples in summaries:
        matches = [event for event in events if event['published_on'] == published
                   and event['effective_date'] == effective and len(event['removed']) == count
                   and examples.issubset(set(event['added'].values())) and event['source_files']]
        if len(matches) != 1:
            raise ValueError(f'CSI 500 summary {key} requires one corroborating formal adjustment')
        matches[0].setdefault('corroborating_notices', []).append(key)
    return sorted(events,key=lambda x:(x['effective_date'],x['id'])), len(records)


def industry(codes, day, src):
    zip_path = ROOT/'datasets/two_year/sector-sources/shenwan_industry.zip'
    if not zip_path.exists():
        blob = src.get('historical-sw.zip', SECTORS_URL,timeout=30)
    else:
        blob = zip_path.read_bytes()
    if digest(blob) != SECTORS_SHA:
        raise ValueError('Industry anchor hash mismatch')
    with ZipFile(io.BytesIO(blob)) as z, tempfile.TemporaryDirectory() as td, duckdb.connect() as db:
        def load(file, where):
            path = Path(td)/file
            path.write_bytes(z.read('shenwan_industry/'+file))
            return db.read_parquet(str(path)).filter(where).df()
        labels = load('industry_catalog.parquet',"level=1 AND date='2026-10-22'")
        latest = load('industry_latest.parquet','level=1')
    names = labels.set_index('industry_code').industry_name.to_dict()
    heads = latest.assign(stock_code=latest.symbol.str[:6], industry=latest.industry_code.map(names))
    base = heads.set_index('stock_code').industry.to_dict()
    source_day = latest.date.max().date()
    if source_day > day:
        raise ValueError('Industry anchor would postdate the signal day')
    result = pd.DataFrame({'stock_code':sorted(codes)})
    result['industry'] = result.stock_code.map(base)
    result['industry_source_date'] = str(source_day)
    source = {'archive_url':SECTORS_URL,'archive_sha256':SECTORS_SHA,'archive_through':str(source_day)}
    try:
        raw = src.get('sw-classification.xls',SW_LIVE,timeout=7)
        live = pd.read_excel(io.BytesIO(raw),dtype=str).rename(columns={'股票代码':'stock_code','计入日期':'start',
                                                                        '更新日期':'updated','行业代码':'industry_code'})
        live['start'] = pd.to_datetime(live.start, errors='coerce')
        live['updated'] = pd.to_datetime(live.updated, errors='coerce')
        possible = live[live.stock_code.isin(codes) & live.start.le(pd.Timestamp(day)) &
                        live.updated.le(pd.Timestamp(day))].copy()
        possible = possible.sort_values(['start','updated']).drop_duplicates('stock_code',keep='last')
        possible['industry'] = ('S'+possible.industry_code.str.extract(r'^S?(\d{2})')[0]).map(names)
        fresh = possible[possible.industry.notna()].set_index('stock_code')
        result['industry'] = result.stock_code.map(fresh.industry).fillna(result.industry)
        result['industry_source_date'] = (result.stock_code.map(fresh.updated.dt.strftime('%Y-%m-%d'))
                                          .fillna(result.industry_source_date))
        source['live_mapped'] = len(fresh)
    except (URLError, TimeoutError, ValueError, KeyError, AttributeError) as e:
        source['live_unavailable'] = str(e)
        source['live_mapped'] = 0
    # Independent current classification check; a different provider cannot rename the strategy's industry.
    def current(batch):
        params={'reportName':'RPT_F10_ORG_BASICINFO','columns':'SECURITY_CODE,BOARD_NAME_1LEVEL',
                'filter':'(SECURITY_CODE in ('+','.join('"'+c+'"' for c in batch)+'))',
                'sortColumns':'SECURITY_CODE','sortTypes':'1','pageSize':500}
        body=json.loads(src.get('industry-check-'+batch[0]+'.json',EM_BOARD+'?'+urlencode(params),timeout=10))
        return {r['SECURITY_CODE']:r['BOARD_NAME_1LEVEL'] for r in body['result']['data']}
    batches = [result.stock_code.tolist()[i:i+50] for i in range(0,len(result),50)]
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            checks = {code:name for batch in pool.map(current,batches) for code,name in batch.items()}
    except (URLError, TimeoutError, ValueError, KeyError, TypeError) as e:
        source['crosscheck_warning'] = str(e)
        checks = {}
    result['crosscheck_board'] = result.stock_code.map(checks)
    conflict = result.crosscheck_board.notna() & result.industry.notna() & result.crosscheck_board.ne(result.industry)
    source.update(covered=int(result.industry.notna().sum()),crosscheck_covered=len(checks),
                  crosscheck_differences=result.loc[conflict,'stock_code'].tolist())
    return result, source


def apply_change(members, event):
    removed, added = set(event['removed']), event['added']
    if not removed.issubset(members) or not set(added).isdisjoint(members):
        raise ValueError(f'Published change {event["id"]} disagrees with effective membership')
    next_members = {k:v for k,v in members.items() if k not in removed}
    next_members.update(added)
    if len(next_members) != 500:
        raise ValueError(f'Unbalanced CSI 500 change in {event["id"]}')
    return next_members


def prior_context(day, directory):
    """Look up the previous actual collection only when called inside the daily context tree."""
    if directory.parent.name != str(day) or directory.parent.parent.name != 'context':
        return None
    captures = sorted(directory.parent.parent.glob('????-??-??/*/roster_manifest.json'), reverse=True)
    for filename in captures:
        prior_day = date.fromisoformat(filename.parent.parent.name)
        if prior_day >= day:
            continue
        receipt = json.loads(filename.read_bytes())
        prior_file = filename.parent/'roster.csv'
        if receipt['date'] != str(prior_day) or digest(prior_file.read_bytes()) != receipt['roster_sha256']:
            raise ValueError('Previous roster mismatch')
        frame = pd.read_csv(prior_file,dtype={'stock_code':str})
        members = dict(zip(frame.stock_code,frame.name))
        if len(members) != 500:
            raise ValueError('Previous roster has the wrong member count')
        return prior_day, members, filename, receipt['roster_sha256'], receipt.get('pending_changes', [])
    return None


def capture_context(day, directory):
    """Archive a dated input, or verify and reuse a completed capture in the same staging directory."""
    day = pd.Timestamp(day).date()
    directory = Path(directory)
    receipt_path = directory/'roster_manifest.json'
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text())
        roster_path = directory/'roster.csv'
        if receipt['date']!=str(day) or digest(roster_path.read_bytes())!=receipt['roster_sha256']:
            raise ValueError('Mismatched roster receipt')
        for name, resource in receipt['sources'].items():
            if digest((directory/'roster_raw'/name).read_bytes()) != resource['sha256']:
                raise ValueError(f'Changed roster source {name}')
        return pd.read_csv(roster_path,dtype={'stock_code':str}),receipt
    src = Sources(directory/'roster_raw')
    if day > pd.Timestamp.now(tz=CST).date():
        raise ValueError('A future roster cannot be sealed as observed')
    stamp, members, anchor_id = anchor(day,src)
    previous = prior_context(day, directory)
    compare_from = min(stamp, previous[0]) if previous else stamp
    events, notice_count = announced(day,compare_from,src)
    # Preserve previously announced distant effective dates past the bulletin-query horizon.
    if previous:
        known = {event['id']:event for event in previous[4]}
        known.update({event['id']:event for event in events})
        events = sorted(known.values(),key=lambda entry:(entry['effective_date'],entry['id']))
    applied, pending = [], []
    for event in events:
        effective = date.fromisoformat(event['effective_date'])
        if effective > day:
            pending.append(event)
        elif effective > stamp:
            members = apply_change(members,event)
            applied.append(event)
    prior_check = None
    if previous is not None:
        prior_day, expected, filename, roster_hash, _ = previous
        initial_codes = set(expected)
        for event in events:
            if prior_day < date.fromisoformat(event['effective_date']) <= day:
                expected = apply_change(expected,event)
        if set(expected) != set(members):
            raise ValueError('Changes since the previous roster disagree with the new official roster')
        prior_check = {'date':str(prior_day),'path':str(filename),'sha256':roster_hash,
                       'removed':sorted(initial_codes-set(members)),'added':sorted(set(members)-initial_codes)}
    expected = members
    for event in pending:
        expected = apply_change(expected,event)
    if len(members) != 500:
        raise ValueError('Unexpected effective member count')
    result, provenance = industry(members, day, src)
    result.insert(0,'date',str(day))
    result.insert(2,'name',result.stock_code.map(members))
    result.insert(3,'member',True)
    path = directory/'roster.csv'
    result.to_csv(path,index=False)
    receipt = {'date':str(day),'collected_at':now(),'observed_roster_date':str(stamp),'anchor_source':anchor_id,
               'asof_status':'contemporaneous' if pd.Timestamp.now(tz=CST).date()==day else 'historical_reconstruction',
               'prior_roster_check':prior_check,'official_bulletins_checked':notice_count,'applied_changes':applied,'pending_changes':pending,
               'member_count':len(result),'industry':provenance,'roster_sha256':digest(path.read_bytes()),
               'sources':dict(sorted(src.files.items()))}
    receipt_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
    return result, receipt


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day',type=date.fromisoformat)
    parser.add_argument('directory',type=Path)
    args=parser.parse_args()
    _, result=capture_context(args.day,args.directory)
    print(json.dumps({k:v for k,v in result.items() if k!='sources'},ensure_ascii=False,indent=2))
