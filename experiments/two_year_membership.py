"""Correct month-end CSI 500 membership dates with actual announced constituent changes."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote
from urllib.request import urlopen

import duckdb
import pandas as pd

from .two_year_quotes import START, END, PARENT_SHA, sha

DETAIL = 'https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementById?id={}&lang=cn'
# Release after the indexed session's close; each effective open is computed from the exchange calendar.
REGULAR = [
    (15471, '2024-12-13', '2024-12-31', 'e40f15343f472f08a6cb296d7c7bae02fdca90761ec5d19aaf768fe9b09d1e81'),
    (15690, '2025-06-13', '2025-06-30', '6a114671b42b99264afb5e6d476bbc1bc58249da5424f7cd3882689011b642b8'),
    (3006000, '2025-12-12', '2025-12-31', 'e8d0279d40e5e351d16a5e95a7cd177651d7704fe588c318e1af4bd5ac87e268'),
]
# Candidate interim adjustments identified in CSI's announcement search for 样本, 临时,
# 调整沪深300, and 000905 for the 2024/25 period. Audit the attachment, not just its title.
INTERIM_CHECKS = [15342,15357,15390,15546,15575,15613,15648,1006022,1006042]


def notice(source, identifier):
    metadata = source / f'{identifier}.json'
    detail_url = DETAIL.format(identifier)
    if not metadata.exists():
        metadata.write_bytes(urlopen(detail_url,timeout=45).read())
    data = json.loads(metadata.read_bytes())['data']
    if data['id'] != identifier:
        raise ValueError('Unexpected CSI notice ID')
    attachment, = data['enclosureList']
    archive = source / f"{identifier}-{attachment['fileName']}"
    if not archive.exists():
        archive.write_bytes(urlopen(quote(attachment['fileUrl'],safe=':/'),timeout=45).read())
    return data,archive,{'url':detail_url,'published':data['publishDate'],'attachment_url':attachment['fileUrl'],
                         'attachment_sha256':sha(archive)}


def parse_regular(path):
    text = subprocess.check_output(['pdftotext','-layout',str(path),'-'],text=True)
    segment = text.split('中证 500 指数样本调整名单：',1)[1].split('中证 1000',1)[0]
    rows = [re.findall(r'(?<!\d)\d{6}(?!\d)', line) for line in segment.splitlines()]
    pairs = [row for row in rows if len(row)==2]
    if len(pairs)!=50 or text.find('调出名单') < 0 or text.find('调入名单') < 0:
        raise ValueError('Unexpected official adjustment table')
    return [{c.replace('300114','302132') for c in column} for column in zip(*pairs,strict=True)]


def build(snapshot,out):
    if sha(snapshot/'manifest.json')!=PARENT_SHA:
        raise ValueError('Wrong parent snapshot')
    source=out/'member-sources'
    source.mkdir(parents=True,exist_ok=True)
    with duckdb.connect(str(snapshot/'market.duckdb'),read_only=True) as db:
        original = db.execute('SELECT date,stock_code FROM csi500_members WHERE date BETWEEN ? AND ?',
                              [START,END]).df()
    original['stock_code']=original.stock_code.replace({'300114':'302132'})
    base = original.groupby('date').stock_code.agg(set).sort_index()
    if len(base)!=557 or not base.map(len).eq(500).all():
        raise ValueError('Invalid pinned parent')
    current = base.copy()
    sources = {}
    changes = []
    corrected_days = []
    for identifier,closing,month_end,digest in REGULAR:
        info,attachment,metadata=notice(source,identifier)
        closing=pd.Timestamp(closing)
        after=pd.Timestamp(month_end)
        effective = base.index[base.index.get_loc(closing)+1]
        wording = f'{closing.year}年{closing.month}月{closing.day}日收市后生效'
        if (digest!=metadata['attachment_sha256'] or wording not in re.sub('<[^>]*>','',info['content']) or
                pd.Timestamp(info['publishDate'])>=effective):
            raise ValueError(f'Unverified effective time for {identifier}')
        removed, added = parse_regular(attachment)
        prior, later = base.loc[closing],base.loc[after]
        if removed!=prior-later or added!=later-prior or len(added)!=50:
            raise ValueError(f'Official changes conflict with parent rosters at {identifier}')
        for day in base.index[(base.index>=effective)&(base.index<after)]:
            if base.loc[day]!=prior:
                raise ValueError('An unexpected intervening roster requires its own effective date')
            current.at[day] = (prior-removed)|added
            corrected_days.append(day.date().isoformat())
        for kind,stocks in [('remove',removed),('add',added)]:
            changes.extend({'effective_date':effective.date().isoformat(),'notice':identifier,'kind':kind,
                            'stock_code':stock} for stock in sorted(stocks))
        sources[identifier]={**metadata,'effective':effective.date().isoformat(),'removed':len(removed),'added':len(added)}
    for identifier in INTERIM_CHECKS:
        _,path,meta=notice(source,identifier)
        sheets=pd.read_excel(path,sheet_name=None,header=None,dtype=str)
        for sheet in sheets.values():
            # Sheets identify the broad index in their first two columns; many related
            # sector, industry and weighting variants also contain 500 in their names.
            if sheet.iloc[:,0].str.zfill(6).eq('000905').any() or sheet.iloc[:,1].str.strip().eq('中证500').any():
                raise ValueError(f'Additional CSI 500 change at {identifier}')
        sources[identifier]=dict(meta,checked_interim_000905_rows=0)
    rows=[(day,stock) for day,stocks in current.items() for stock in sorted(stocks)]
    members = pd.DataFrame(rows,columns=['date','stock_code'])
    if members.duplicated().any() or not members.groupby('date').size().eq(500).all():
        raise ValueError('Invalid final membership')
    with duckdb.connect(config={'threads':1}) as db:
        db.register('members',members)
        db.execute('COPY members TO ? (FORMAT PARQUET)',[str(out/'membership.parquet')])
    pd.DataFrame(changes).to_csv(out/'membership-changes.csv',index=False)
    receipt={'parent_sha256':PARENT_SHA,'sources':sources,'dates':len(base),'constituent_days':len(members),
             'repaired_dates':corrected_days,'repaired_sessions':len(corrected_days),
             'removed_and_replaced_constituent_days':sum(len(base[d]-current[d]) for d in base.index),
             'membership_sha256':sha(out/'membership.parquet')}
    (out/'membership_manifest.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print({k:v for k,v in receipt.items() if k not in ['sources','repaired_dates']})


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    build(args.snapshot,args.output)
