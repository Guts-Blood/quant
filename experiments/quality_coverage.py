"""Audit point-in-time cash-earnings quality coverage in the published CSI500 pilot."""

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from factorlab.data.asof import asof_records, flow_periods

PINS = Path(__file__).resolve().parents[1] / 'configs' / 'market-data'
METRICS = {'operating_cash_flow', 'net_profit', 'total_assets'}
FIELDS = ['cfo_reported', 'profit_reported', 'cfo_ttm', 'profit_ttm', 'assets_start', 'assets_end']


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def strict_fields(facts, cutoff, mode):
    """Evaluate coherent TTM endpoints for the latest relevant, visible filing."""
    chosen = asof_records(facts, cutoff, mode=mode)
    flows = flow_periods(facts, cutoff, mode=mode)
    records = []
    for symbol, company in chosen.groupby('symbol'):
        period = company.period_end.max()
        current = company[company.period_end.eq(period)]
        assets = company[company.field.eq('total_assets.instant')].set_index('period_end').value
        ttm = flows[(flows.symbol == symbol) & (flows.period_end == period) & (flows.basis == 'ttm')]
        values = ttm.set_index('metric').value
        current_metrics = set(current.loc[current.value.notna(), 'metric'])
        start = period - pd.DateOffset(years=1)
        records.append({
            'symbol': symbol, 'filing_period': period, 'filing_sources': '|'.join(sorted(set(current.source_id))),
            'cfo_reported': 'operating_cash_flow' in current_metrics,
            'profit_reported': 'net_profit' in current_metrics,
            'cfo_ttm': values.get('operating_cash_flow', np.nan),
            'profit_ttm': values.get('net_profit', np.nan),
            'assets_start': assets.get(start, np.nan), 'assets_end': assets.get(period, np.nan),
        })
    return pd.DataFrame(records, columns=['symbol', 'filing_period', 'filing_sources', *FIELDS])


def classes(industries):
    # The pilot's first-level Shenwan financial industries. Real estate stays in scope.
    normalized = industries.astype('string').str.strip().str.replace(r'(?:Ⅰ|I|Ⅱ|II|\(申万\))$', '', regex=True)
    return np.select(
        [normalized.isna() | normalized.fillna('').eq(''), normalized.isin(['银行', '非银金融'])],
        ['unknown', 'financial'], default='nonfinancial',
    )


def vendor_reports(bulk, day):
    # Date-only announcements become usable at the next local midnight.
    available = bulk[bulk.pub_date.lt(day)]
    latest = available.sort_values(['stock_code', 'stat_date', 'pub_date']).drop_duplicates('stock_code', keep='last')
    return latest[['stock_code', 'stat_date', 'pub_date', 'net_profit']].rename(columns={
        'stock_code': 'symbol', 'stat_date': 'vendor_period', 'pub_date': 'vendor_publication',
        'net_profit': 'vendor_net_profit',
    })


def collect(snap, pin):
    manifest = json.loads(pin.read_bytes())
    required = ['csi500.tsv', 'valuation.parquet', 'statement_facts.parquet', 'fundamentals.parquet', 'calendar.txt']
    specs = {f['name']: f['sha256'] for f in manifest['files']}
    for name in required:
        if checksum(snap / name) != specs[name]:
            raise ValueError(f'Unexpected SHA-256 for {name}')
    with duckdb.connect() as db:
        valuations = db.read_parquet(str(snap / 'valuation.parquet')).project('date, stock_code as symbol, industry').df()
        facts = db.read_parquet(str(snap / 'statement_facts.parquet')).df()
        bulk = db.read_parquet(str(snap / 'fundamentals.parquet')).df()
    periods = pd.read_csv(snap / 'csi500.tsv', sep='\t', names=['symbol', 'start', 'end'], parse_dates=['start', 'end'])
    periods['symbol'] = periods.symbol.str[2:]
    valuations.date = pd.to_datetime(valuations.date)
    bulk[['pub_date', 'stat_date']] = bulk[['pub_date', 'stat_date']].apply(pd.to_datetime)
    bulk = bulk[bulk.stock_code.isin(periods.symbol)]
    calendar = pd.DatetimeIndex(pd.read_csv(snap / 'calendar.txt', header=None, parse_dates=[0])[0])
    calendar = calendar[(calendar >= manifest['common']['common_start']) & (calendar <= manifest['common']['common_end'])]
    first_trade = pd.Timestamp(json.loads((PINS / 'execution-pilot.json').read_bytes())['first_trade'])
    next_session = dict(zip(calendar[:-1], calendar[1:]))
    selected = facts[facts.metric.isin(METRICS) & facts.unit.eq('CNY')]
    if selected.empty:
        raise ValueError('No versioned filing inputs')
    variants, daily = {}, []
    for day in calendar:
        roster = periods[periods.start.le(day) & periods.end.ge(day)][['symbol']]
        if len(roster) != 500 or roster.symbol.duplicated().any():
            raise ValueError(f'Invalid membership on {day}')
        cross = roster.merge(valuations[valuations.date.eq(day)][['symbol', 'industry']], how='left', validate='one_to_one')
        cross['industry_group'] = classes(cross.industry)
        cross = cross.merge(vendor_reports(bulk, day), on='symbol', how='left', validate='one_to_one')
        cutoff = (day + pd.Timedelta(hours=16)).tz_localize('Asia/Shanghai')
        for mode in ('public', 'observed'):
            allowed = pd.to_datetime(selected.available_at, utc=True) <= cutoff
            if mode == 'observed':
                allowed &= pd.to_datetime(selected.ingested_at, utc=True) <= cutoff
            key = (mode, tuple(selected.index[allowed]))
            if key not in variants:
                variants[key] = strict_fields(selected, cutoff, mode)
            available = variants[key]
            if mode == 'public':
                cross = cross.merge(available, on='symbol', how='left', validate='one_to_one')
            else:
                supported = available.dropna(subset=['cfo_ttm', 'profit_ttm', 'assets_start', 'assets_end'])
                supported = supported[(supported.assets_start > 0) & (supported.assets_end > 0)]
                cross['observed_complete_period'] = pd.to_datetime(cross.symbol.map(supported.set_index('symbol').filing_period))
        cross['signal_date'] = day
        trade = next_session.get(day, pd.NaT)
        cross['replay_trade_date'] = trade if trade >= first_trade else pd.NaT
        required_period = cross[['vendor_period', 'filing_period']].max(axis=1)
        cross['current_filing'] = cross.filing_period.notna() & cross.filing_period.eq(required_period)
        eligible = cross.industry_group.eq('nonfinancial')
        cross['observed_scoreable'] = eligible & cross.observed_complete_period.eq(required_period)
        complete = cross[['cfo_ttm', 'profit_ttm', 'assets_start', 'assets_end']].notna().all(axis=1)
        complete &= (cross.assets_start > 0) & (cross.assets_end > 0) & cross.current_filing & eligible
        cross['public_scoreable'] = complete
        cross['quality_score'] = ((cross.cfo_ttm - cross.profit_ttm) / ((cross.assets_start + cross.assets_end) / 2)).where(complete)
        cross['reason'] = np.select([
            cross.industry_group.eq('financial'), cross.industry_group.eq('unknown'), cross.filing_period.isna(),
            ~cross.current_filing, ~complete,
        ], ['financial_excluded', 'industry_unclassified', 'no_visible_versioned_filing', 'filing_older_than_vendor_period',
            'missing_field_or_period'], default='ready')
        for col in ['cfo_reported', 'profit_reported']:
            cross[col] = cross[col].eq(True)
        daily.append(cross)
    return pd.concat(daily, ignore_index=True), specs


def summary(cross, scope):
    nonfin = cross[cross.industry_group.eq('nonfinancial')]
    rows = []
    masks = {
        'all_members': pd.Series(True, index=cross.index), 'financial': cross.industry_group.eq('financial'),
        'industry_unknown': cross.industry_group.eq('unknown'), 'nonfinancial': cross.industry_group.eq('nonfinancial'),
        'vendor_profit_present': nonfin.vendor_net_profit.notna(), 'visible_filing': nonfin.filing_period.notna(),
        'reported_cash_flow': nonfin.cfo_reported, 'reported_net_profit': nonfin.profit_reported,
        'ttm_cash_flow': nonfin.cfo_ttm.notna(), 'ttm_net_profit': nonfin.profit_ttm.notna(),
        'begin_assets': nonfin.assets_start.notna(), 'end_assets': nonfin.assets_end.notna(),
        'reconstructable_score': nonfin.public_scoreable, 'historically_ingested_score': nonfin.observed_scoreable,
    }
    for name, mask in masks.items():
        panel = cross if name in ('all_members', 'financial', 'industry_unknown', 'nonfinancial') else nonfin
        passed = panel.loc[mask]
        rows.append({'scope':scope, 'measure':name, 'security_days':len(passed), 'unique_symbols':passed.symbol.nunique(),
                     'denominator_security_days':len(panel), 'denominator_unique_symbols':panel.symbol.nunique()})
    return pd.DataFrame(rows)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('snapshot', type=Path)
    args.add_argument('output', type=Path)
    a = args.parse_args()
    pin = PINS / '2026-11-25-pilot-v1.json'
    cross, specs = collect(a.snapshot, pin)
    out = a.output
    out.mkdir(parents=True, exist_ok=True)
    if cross[['signal_date','symbol']].duplicated().any():
        raise ValueError('Duplicate membership row')
    replay = cross[cross.replay_trade_date.notna()]
    expected = json.loads(pin.read_bytes())['common']['common_sessions']
    if len(cross) != expected * 500 or len(replay) != 19 * 500:
        raise ValueError('Unexpected coverage window')
    measures = pd.concat([summary(cross, 'full_80'), summary(replay, 'replay_19')], ignore_index=True)
    first = ['signal_date', 'replay_trade_date', 'symbol', 'industry', 'industry_group', 'reason']
    cross[first + [c for c in cross if c not in first]].sort_values(['signal_date','symbol']).to_csv(
        out / 'member_days.csv.gz', index=False, compression={'method':'gzip', 'mtime':0})
    measures.to_csv(out / 'coverage_summary.csv', index=False, encoding='utf-8-sig')
    dist = replay.groupby(['industry_group', 'industry'], dropna=False).agg(security_days=('symbol','size'), unique_symbols=('symbol','nunique'),
        source_filing_days=('filing_period','count'), quality_score_days=('public_scoreable','sum')).reset_index()
    dist.to_csv(out / 'replay_by_industry.csv', index=False, encoding='utf-8-sig')
    by_day = replay.assign(nonfinancial=replay.industry_group.eq('nonfinancial'), financial=replay.industry_group.eq('financial'),
        unknown=replay.industry_group.eq('unknown'), visible=(replay.industry_group.eq('nonfinancial') & replay.filing_period.notna()),
        ready=(replay.industry_group.eq('nonfinancial') & replay.public_scoreable)).groupby(['signal_date','replay_trade_date']).agg(
            members=('symbol','size'), nonfinancial=('nonfinancial','sum'), financial=('financial','sum'), industry_unknown=('unknown','sum'),
            nonfinancial_visible_filing=('visible','sum'), nonfinancial_scoreable=('ready','sum')).reset_index()
    by_day.to_csv(out / 'replay_by_day.csv', index=False, encoding='utf-8-sig')
    print(measures.to_string(index=False))


if __name__ == '__main__':
    main()
