"""Read implemented unrestricted-share listing dates from the issuer's distribution notice."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def acquire(path, url, post=None):
    if not path.exists():
        for attempt in range(3):
            try:
                request = Request(url,data=None if post is None else urlencode(post).encode(),headers={
                    'User-Agent':'Mozilla/5.0','Origin':'https://www.cninfo.com.cn',
                    'Referer':'https://www.cninfo.com.cn/new/disclosure/stock'})
                with urlopen(request,timeout=30) as response:
                    payload = response.read()
                if payload.startswith(b'\x1f\x8b'):
                    payload = gzip.decompress(payload)
                if not payload or (path.suffix=='.pdf' and not payload.startswith(b'%PDF-')):
                    raise ValueError(f'Unusable issuer disclosure {url}')
                temp=path.with_suffix('.tmp')
                temp.write_bytes(payload)
                temp.replace(path)
                break
            except (ValueError, OSError):
                if attempt==2:
                    raise
                time.sleep(attempt+1)
    payload=path.read_bytes()
    receipt={'file':f'notices/{path.name}','url':url,'sha256':hashlib.sha256(payload).hexdigest()}
    if post:
        receipt['post_parameters']=post
    return payload,receipt


def issuer_dates(text, row):
    for page, content in enumerate(text.split('\f'),1):
        dense=re.sub(r'\s+','',content)
        # Shenzhen notices state the first day of trading explicitly.
        match=re.search(r'(?:起始交易日|新增可流通股份的?上市日)[为：是系]*(?:\(R\+1\)|（R\+1）)?(\d{4})年(\d{1,2})月(\d{1,2})日',dense)
        if match:
            return date(*map(int,match.groups())).isoformat(),None,page,match.group(0)
        # Shanghai "relevant dates" table begins with record and ex dates. Subsequent
        # fields are listing and cash dates; accept automatic extraction only when unambiguous.
        if not ('相关日期' in dense and '股权登记日' in dense and '市日' in dense):
            continue
        for line in content.splitlines():
            values=[date(*map(int,t)).isoformat() for t in re.findall(r'(\d{4})[/-](\d{1,2})[/-](\d{1,2})',line)]
            if len(values)>=3 and values[:2]==[row.record_date.date().isoformat(),row.date.date().isoformat()] and len(set(values[2:]))==1:
                return values[2],None,page,line.strip()
    for page,content in enumerate(text.split('\f'),1):
        dense=re.sub(r'\s+','',content)
        match=re.search(r'(?:此次转增的股份将于|本次所转增股于|本次所送（转）股于)(\d{4})年(\d{1,2})月(\d{1,2})日.{0,35}(直接划入其证券账户|直接记入股东证券账户)',dense)
        if match:
            return None,date(*map(int,match.groups()[:3])).isoformat(),page,match.group(0)
    raise ValueError(f'No verified listing date in {row.stock_code} {row.notice_date.date()}')


def issuer_share_dates(result, raw, workers):
    folder=raw/'notices'
    folder.mkdir(exist_ok=True)
    url='https://www.cninfo.com.cn/new/data/szse_stock.json'
    directory,meta=acquire(folder/'orgs.json',url)
    orgs={r['code']:r['orgId'] for r in json.loads(directory)['stockList']}
    def find(row):
        code=row.stock_code
        notice=row.notice_date.date().isoformat()
        params={'pageNum':1,'pageSize':30,'column':'sse' if code.startswith('6') else 'szse',
                'tabName':'fulltext','plate':'','stock':code+','+orgs[code],
                'seDate':notice+'~'+notice,'searchkey':'','isHLtitle':'true','sortName':'','sortType':''}
        index,index_meta=acquire(folder/f'listing-{code}-{notice}.json','https://www.cninfo.com.cn/new/hisAnnouncement/query',params)
        announcements=json.loads(index)['announcements'] or []
        docs=[r for r in announcements if re.search(r'(权益分派|权益分配|利润分配|转增股本)实施的?公告',r['announcementTitle'])]
        if len(docs)!=1 or docs[0]['secCode']!=code:
            raise ValueError(f'Ambiguous implementation notice for {code} {notice}')
        doc=docs[0]
        url='https://static.cninfo.com.cn/'+doc['adjunctUrl']
        path=folder/f'{code}-{notice}.pdf'
        _,doc_meta=acquire(path,url)
        text=subprocess.check_output(['pdftotext','-layout',path,'-'],text=True)
        listing,credit,page,evidence=issuer_dates(text,row)
        status='issuer_listing' if listing else 'issuer_credit_only'
        return ((code,row.date),{'share_listing_date':listing,'share_credit_date':credit,'share_date_status':status,'listing_source':url,'listing_source_page':page,
                                 'listing_evidence':evidence},[index_meta,doc_meta])
    records=list(result[result.bonus_ratio>0].itertuples())
    with ThreadPoolExecutor(max_workers=workers) as pool:
        checks=list(pool.map(find,records))
    return {key:values for key,values,_ in checks}, [meta]+[receipt for _,_,receipts in checks for receipt in receipts]
