"""Archive observed corporate-action sources and settle a requested A-share paper universe."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timezone
import hashlib
import gzip
import json
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd

from .two_year_actions import day, fetch_month, fetch_security, per_share
from .two_year_share_notices import issuer_share_dates

CST = ZoneInfo('Asia/Shanghai')


def clock():
    return datetime.now(timezone.utc)


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frame(path):
    if path.suffix == '.parquet':
        with duckdb.connect() as db:
            return db.read_parquet(str(path)).df()
    return pd.read_csv(path, dtype={'stock_code': str})


def requested(path, session):
    data = frame(path)
    if 'date' in data:
        data = data[pd.to_datetime(data.date).dt.date.eq(session)]
    if data.empty or data.stock_code.duplicated().any() or not data.stock_code.str.fullmatch(r'\d{6}').all():
        raise ValueError('Expected one row per requested six-digit member or held code')
    return sorted(data.stock_code)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode()


def event_terms(bulk, reports, session):
    """Reconcile multiple (including same-ex-date) plans. Require independent amount/date agreement."""
    current = [r for r in reports if day(r.get('EX_DIVIDEND_DATE')) == session.isoformat()
               and r.get('ASSIGN_PROGRESS') == '实施方案']
    plans = [r for r in bulk if r.get('ASSIGN_PROGRESS')=='实施分配']
    if len(plans) != len(bulk):
        raise ValueError('unimplemented_cross_section_plan')
    if not current and not plans:
        return dict(action='none',cash_per_share=0.,bonus_ratio=0.,record_date=None,pay_date=None,
                    notice_date=None,plan_count=0,action_status='ok')
    if not current:
        raise ValueError('no_issuer_profile_for_ex_date')
    def terms(profile):
        text = re.sub(r'\s+', '',profile)
        match = re.fullmatch(r'10(?:送([\d.]+)股?)?(?:转(?:增)?([\d.]+)股?)?(?:派([\d.]+)元)?',text)
        if not match or not any(match.groups()):
            raise ValueError('unparsed_implemented_distribution')
        bonus, transfer, cash = map(per_share,match.groups())
        return cash,bonus+transfer
    pairs=[terms(r['IMPL_PLAN_PROFILE']) for r in current]
    available=list(pairs)
    for r in plans:
        expected = per_share(r['PRETAX_BONUS_RMB']), per_share(r['BONUS_RATIO'])+per_share(r['IT_RATIO'])
        if expected not in available:
            raise ValueError('distribution_amount_disagreement')
        available.remove(expected)
    cash=sum(x[0] for x in pairs); bonus=sum(x[1] for x in pairs)
    records={day(r['EQUITY_RECORD_DATE']) for r in current}
    payments={day(r.get('PAY_CASH_DATE')) for r, (amt,_) in zip(current,pairs) if amt>0}
    notices=[day(r.get('NOTICE_DATE')) for r in current]
    if (len(records)!=1 or None in records or max(records)>=session.isoformat()
            or not all(notices) or max(notices)>=session.isoformat()):
        raise ValueError('unverified_record_or_notice_date')
    if cash>0 and (len(payments)!=1 or None in payments or min(payments)<session.isoformat()):
        raise ValueError('unverified_or_multiple_payment_dates')
    return dict(action='shares' if bonus else 'cash',cash_per_share=float(cash),bonus_ratio=float(bonus),
                record_date=records.pop(),pay_date=next(iter(payments),None),notice_date=max(notices),
                plan_count=len(pairs),action_status='ok')


def collect(codes_path, session, out, workers=8):
    if clock().astimezone(CST).date() < session:
        raise ValueError('Cannot collect a future session')
    codes=requested(codes_path,session)
    partition=out/session.isoformat()
    partition.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=partition) as staging:
        dst=Path(staging)
        raw=dst/'raw'
        raw.mkdir()
        started=clock()
        bulk,receipts=fetch_month(raw,(session,session))
        snapshots={r['file']:clock().isoformat() for r in receipts}
        by_code={}
        for r in bulk:
            if day(r['EX_DIVIDEND_DATE'])!=session.isoformat():
                raise ValueError('Unexpected ex date in daily action response')
            by_code.setdefault(r['SECURITY_CODE'],[]).append(r)
        def capture(code):
            try:
                rows,receipt=fetch_security(raw,code)
                observed=clock().isoformat()
                raw_bytes=(raw/receipt['file']).read_bytes()
                obj=json.loads(gzip.decompress(raw_bytes) if raw_bytes.startswith(b'\x1f\x8b') else raw_bytes)
                try:
                    if 'fhyx' not in obj:
                        raise ValueError('issuer_action_coverage_unconfirmed')
                    terms=event_terms(by_code.get(code,[]),rows,session)
                except (KeyError,ValueError,ArithmeticError) as exc:
                    terms={'action_status':str(exc)}
                return {'stock_code':code,'date':session,'action_observed_at':observed,**terms},receipt
            except (ValueError,OSError,KeyError) as exc:
                return {'stock_code':code,'date':session,'action_observed_at':clock().isoformat(),
                        'action_status':'issuer_feed_unavailable: '+type(exc).__name__},None
        results=[]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for row,receipt in pool.map(capture,codes):
                results.append(row)
                if receipt:
                    snapshots[receipt['file']]=row['action_observed_at']
                    receipts.append(receipt)
        result=pd.DataFrame(results)
        for name in ('action','cash_per_share','bonus_ratio','record_date','pay_date','notice_date','plan_count'):
            if name not in result: result[name]=None
        for field in ('date','record_date','pay_date','notice_date'):
            result[field]=pd.to_datetime(result[field])
        result['share_listing_date']=pd.NaT
        for idx, row in result[result.bonus_ratio.fillna(0)>0].iterrows():
            try:
                listing,refs=issuer_share_dates(result.loc[[idx]],raw,workers=1)
                evidence=listing[(row.stock_code,row.date)]
                result.at[idx,'share_listing_date']=pd.to_datetime(evidence['share_listing_date'])
                result.at[idx,'listing_source']=evidence['listing_source']
                if pd.isna(result.at[idx,'share_listing_date']):
                    result.at[idx,'action_status']='issuer_share_listing_date_unverified'
                receipts.extend(refs)
                for meta in refs: snapshots[meta['file']]=clock().isoformat()
            except (OSError,ValueError,KeyError) as exc:
                result.at[idx,'action_status']='issuer_share_notice_unavailable: '+type(exc).__name__
            result.at[idx,'action_observed_at']=clock().isoformat()
        for rec in receipts:rec['observed_at']=snapshots[rec['file']]
        with duckdb.connect() as db:
            db.register('events',result)
            db.table('events').write_parquet(str(dst/'actions.parquet'),compression='zstd')
        end=clock()
        manifest={'session':session.isoformat(),'started_at':started.isoformat(),'observed_at':end.isoformat(),
            'type':'paper_execution_source','codes':codes,'codes_sha256':file_hash(codes_path),
            'files':{'actions.parquet':file_hash(dst/'actions.parquet')},'sources':receipts,
            'status_counts':result.action_status.value_counts().to_dict()}
        (dst/'receipt.json').write_bytes(json_bytes(manifest))
        target=partition/started.strftime('%Y%m%dT%H%M%S%fZ')
        os.rename(dst,target)
    return target


def verified_source(path, session, receipt_name):
    manifest_path=path.parent/receipt_name
    meta=json.loads(manifest_path.read_bytes())
    if meta.get('date',meta.get('session')) != session.isoformat():
        raise ValueError(f'Wrong-session source {manifest_path}')
    files=meta.get('files',{})
    if files.get(path.name)!=file_hash(path):
        raise ValueError(f'Input missing from verified file map: {path}')
    return meta


def date_rows(path, session):
    data=frame(path)
    if data.empty or data.stock_code.duplicated().any() or not pd.to_datetime(data.date).dt.date.eq(session).all():
        raise ValueError(f'Duplicate or wrong-session market keys in {path}')
    return data


def settlement_scope(rows, required):
    universe=set(rows.stock_code)
    if not required <= universe:
        raise ValueError('Execution inputs are missing requested target/holding identifiers')
    issues=rows.loc[~rows.execution_ok,['stock_code','execution_issue']].to_dict('records')
    blocking=[issue for issue in issues if issue['stock_code'] in required]
    return {'complete':not blocking,'market_complete':not issues,'row_issues':issues,
            'required_codes':sorted(required),'blocking_issues':blocking}


def assemble(session,market,prior,actions,members,held_paths,out, *, rehearsal=False,required_codes=None):
    import exchange_calendars as xc
    calendar=xc.get_calendar('XSHG')
    prior_day=calendar.previous_session(session.isoformat()).date()
    mmeta=verified_source(market,session,'manifest.json')
    prevmeta=verified_source(prior,prior_day,'manifest.json')
    ameta=verified_source(actions,session,'receipt.json')
    roster_path=members.parent/'roster_manifest.json'
    roster_meta=None
    if roster_path.exists():
        roster_meta=json.loads(roster_path.read_bytes())
        if roster_meta.get('date')!=session.isoformat() or roster_meta.get('roster_sha256')!=file_hash(members):
            raise ValueError('Opening membership is not tied to its dated capture')
    elif not rehearsal:
        raise ValueError('Daily settlement needs the observed effective-membership manifest')
    live=set(requested(members,session))
    if len(live)!=500:
        raise ValueError('Opening membership needs exactly 500 distinct members')
    mandatory=set() if required_codes is None else {str(code) for code in required_codes}
    if not all(re.fullmatch(r'\d{6}',code) for code in mandatory):
        raise ValueError('Required instruments must be six-digit strings')
    for path in held_paths:
        data=frame(path)
        if len(data):
            if 'stock_code' not in data or not data.stock_code.astype(str).str.fullmatch(r'\d{6}').all():
                raise ValueError('Needed list must include six-digit stock_code, even for exits')
            mandatory.update(data.stock_code)
    codes=live|mandatory
    if required_codes is None and not held_paths:
        mandatory=codes.copy()
    quotes=date_rows(market,session)
    previous=date_rows(prior,prior_day)
    closed=date_rows(actions,session)
    result=pd.DataFrame({'stock_code':sorted(codes)})
    result['member']=result.stock_code.isin(live)
    result=result.merge(quotes,on='stock_code',how='left',validate='one_to_one')
    if 'same_session_close' not in quotes or 'same_session_close' not in previous:
        raise ValueError('Need same-session evidence for marks and prior volume')
    previous=previous[previous.same_session_close.eq(True)]
    result=result.merge(previous[['stock_code','close','volume']].rename(
        columns={'close':'prior_close','volume':'prior_volume'}),on='stock_code',how='left',validate='one_to_one')
    result=result.merge(closed.drop(columns='date'),on='stock_code',how='left',validate='one_to_one')
    result['date']=pd.Timestamp(session)
    essential=('open','close','preclose','volume','tradable','is_st','limit_up','limit_down','high','low')
    if not all(name in result for name in essential):
        raise ValueError('Missing market execution columns: '+str(list(set(essential)-set(result))))
    if 'limit_exempt' not in result:
        result['limit_exempt']=False
    result['limit_known']=(result.limit_exempt.eq(True) |
                           (result.limit_up.gt(result.limit_down) & result.limit_down.gt(0)))
    if 'limit_verified' in result:
        result['limit_known'] &= result.limit_verified.eq(True)
    # Reject any unsupported price bands, including a price visibly outside its stated band.
    # Suspended securities can have an unavailable open, but need an explicit status and mark.
    no_bar=(result.close.le(0) | result.close.isna() | result.preclose.isna() |
            result.preclose.le(0) | result.tradable.isna() | result.is_st.isna() |
            result.volume.isna() | result.volume.lt(0))
    no_bar |= ~result.same_session_close.eq(True)
    no_bar |= result.tradable.eq(True) & (result.open.isna() | result.open.le(0) | result.volume.le(0) |
                                          result.high.isna() | result.low.isna())
    incorrect_status=result.tradable.eq(False) & result.volume.gt(0)
    outside=(~result.limit_exempt.eq(True) & result.tradable.eq(True) &
             (result.high.gt(result.limit_up+.005) | result.low.lt(result.limit_down-.005)))
    no_prior=result.prior_volume.isna() | result.prior_volume.lt(0) | result.prior_close.isna() | result.prior_close.le(0)
    unexplained=result.prior_close.sub(result.preclose).abs().gt(.005) & result.action.eq('none')
    action_event=result.action.isin(['shares','cash'])
    approx_ref=(result.prior_close-result.cash_per_share)/(1+result.bonus_ratio)
    # The provider may use a separate differential-dividend reference or rights-issue terms.
    # Require reconciliation if it differs materially from the implemented distribution.
    incompatible=action_event & result.preclose.sub(approx_ref).abs().gt(.015)
    nonstandard_record=action_event & pd.to_datetime(result.record_date).dt.date.ne(prior_day)
    action_bad=result.action_status.ne('ok') | result.action_status.isna()
    # Preserve market status separately from missing/incomplete corporate-action evidence.
    reasons=pd.Series('',index=result.index,dtype='string')
    for mask,label in [(no_bar,'missing_usable_quote'),(incorrect_status,'contradictory_suspension'),
                       (no_prior,'missing_prior_day'),(~result.limit_known,'unverified_band'),
                       (outside,'print_outside_band'),(action_bad,'unknown_action'),
                       (unexplained,'unexplained_reference_change'),(incompatible,'distribution_reference_mismatch'),(nonstandard_record,'record_date_not_prior_close')]:
        reasons.loc[mask.fillna(True)]+=label+'|'
    result['execution_issue']=reasons.str.rstrip('|')
    result['execution_ok']=result.execution_issue.eq('')
    result['strict_ready']=result.execution_ok
    result.loc[unexplained,'action_status']='unexplained_reference_change'
    result['action']=result.action.fillna('unknown').replace({'shares':'stock'})
    result.loc[result.bonus_ratio.gt(0) & result.cash_per_share.gt(0),'action']='cash_stock'
    result.loc[incompatible,'action_status']='distribution_reference_mismatch'
    result.loc[nonstandard_record,'action_status']='record_date_not_prior_close'
    result.loc[action_bad | unexplained | incompatible | nonstandard_record,'action']='unknown'
    result['share_ratio']=result.bonus_ratio
    result['prev_volume']=result.prior_volume
    asof=[ameta['observed_at'],mmeta.get('ingested_at'),prevmeta.get('ingested_at')]
    if roster_meta is not None:
        asof.append(roster_meta['collected_at'])
    if any(x is None or pd.Timestamp(x).tzinfo is None for x in asof):
        raise ValueError('Both market and action receipts need timezone-aware observations')
    latest=max(pd.to_datetime(asof,utc=True))
    result['source_observed_at']=latest.isoformat()
    result['available_at']=latest
    result['strict_cutoff_ok']=result.execution_ok & (latest<=datetime.combine(session,time(16),CST))
    if latest.to_pydatetime()>clock():
        raise ValueError('Input observation time is in the future')
    if clock().astimezone(CST) < datetime.combine(session,time(15),CST):
        raise ValueError('Session has not closed')
    partition=out/session.isoformat()
    partition.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=partition) as stage:
        folder=Path(stage)
        with duckdb.connect() as db:
            db.register('rows',result)
            db.table('rows').write_parquet(str(folder/'execution.parquet'),compression='zstd')
        built=clock()
        scope=settlement_scope(result,mandatory)
        payload={'kind':'execution','date':str(session),'previous_session':str(prior_day),
                 'available_at':latest.isoformat(),'ingested_at':built.isoformat(),
                 'strict_cutoff_ok':built.astimezone(CST)<=datetime.combine(session,time(16),CST),
                 **scope,'rehearsal':rehearsal,'included_codes':len(codes),'member_count':len(live),
                 'retained_exit_codes':sorted(codes-live),'source_files':{
                     'market':file_hash(market),'prior_market':file_hash(prior),'actions':file_hash(actions),
                     'opening_members':file_hash(members),'needed_codes':[file_hash(p) for p in held_paths]},
                 'source_manifests':{'opening_members':file_hash(roster_path) if roster_meta is not None else None,
                                     'market':file_hash(market.parent/'manifest.json'),
                                     'prior_market':file_hash(prior.parent/'manifest.json'),
                                     'actions':file_hash(actions.parent/'receipt.json')},
                 'files':{'execution.parquet':file_hash(folder/'execution.parquet')}}
        (folder/'manifest.json').write_bytes(json_bytes(payload))
        target=partition/built.strftime('%Y%m%dT%H%M%S%fZ')
        os.rename(folder,target)
    return target


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    grab=commands.add_parser('collect')
    grab.add_argument('--codes',type=Path,required=True,help='Unique rows of 6-digit stock_code for members plus held exits')
    grab.add_argument('--workers',type=int,default=8)
    grab.add_argument('--out',type=Path,default=Path('datasets/ep_forward/actions'))
    run=commands.add_parser('assemble')
    for key in ('market','prior','actions','members'):
        run.add_argument('--'+key,type=Path,required=True)
    run.add_argument('--rehearsal',action='store_true')
    run.add_argument('--required',type=Path,help='Account holdings and sealed targets; a header-only file is valid for empty books')
    run.add_argument('--held',type=Path,action='append',default=[])
    run.add_argument('--out',type=Path,default=Path('datasets/ep_forward/execution'))
    for child in (grab,run):
        child.add_argument('--date',type=date.fromisoformat,required=True)
    a=parser.parse_args()
    output=(collect(a.codes,a.date,a.out,a.workers) if a.command=='collect' else
            assemble(a.date,a.market,a.prior,a.actions,a.members,a.held,a.out,rehearsal=a.rehearsal,
                     required_codes=frame(a.required).stock_code.tolist() if a.required else None))
    print(output)


if __name__=='__main__':
    main()
