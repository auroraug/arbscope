import os
import sys
import json
import asyncio
from typing import List, Dict, Tuple
import pandas as pd

try:
    from redis.asyncio import Redis
except Exception:
    try:
        from redis import asyncio as Redis
    except Exception:
        Redis = None

from arbscope.core.database import get_conn, init_db

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379")

def norm_o(x: str) -> str:
    return (x or '').strip().lower()

def load_groups() -> Dict[Tuple[str, str], List[Dict]]:
    conn = get_conn()
    init_db(conn)
    df = pd.read_sql_query(
        """
        SELECT m.platform, m.market_title, m.outcome_title, m.event_key, m.yes_price, m.no_price,
               m.yes_token_id, m.no_token_id, m.slug, e.canonical_name
        FROM market_data m
        LEFT JOIN events e ON e.event_key=m.event_key
        WHERE m.event_key IS NOT NULL
        """,
        conn
    )
    conn.close()
    if df.empty:
        return {}
    df = df[(df['yes_price'].fillna(0) > 0) | (df['no_price'].fillna(0) > 0)]
    grp: Dict[Tuple[str, str], List[Dict]] = {}
    for _, r in df.iterrows():
        key = (r.get('canonical_name') or '', norm_o(r.get('outcome_title') or ''))
        grp.setdefault(key, []).append({
            'platform': r.get('platform'),
            'market_title': r.get('market_title'),
            'outcome_title': r.get('outcome_title'),
            'event': r.get('canonical_name'),
            'yes_price': float(r.get('yes_price') or 0.0),
            'no_price': float(r.get('no_price') or 0.0),
            'yes_token_id': r.get('yes_token_id'),
            'no_token_id': r.get('no_token_id'),
            'slug': r.get('slug')
        })
    screened: Dict[Tuple[str, str], List[Dict]] = {}
    for k, items in grp.items():
        if not items:
            continue
        ys = [x['yes_price'] for x in items if x['yes_price']]
        ns = [x['no_price'] for x in items if x['no_price']]
        if not ys or not ns:
            continue
        min_yes = min(ys)
        min_no = min(ns)
        if (min_yes + min_no) < 1.0:
            screened[k] = items
    return screened

def mirror_no_orderbook(yes_ob: Dict) -> Dict:
    bids = yes_ob.get('bids') or []
    asks = yes_ob.get('asks') or []
    no_bids = [{'price': 1 - x['price'], 'size': x['size']} for x in asks]
    no_asks = [{'price': 1 - x['price'], 'size': x['size']} for x in bids]
    no_bids = sorted(no_bids, key=lambda x: x['price'], reverse=True)
    no_asks = sorted(no_asks, key=lambda x: x['price'])
    return {'bids': no_bids, 'asks': no_asks}

async def load_orderbooks_for_group(r: Redis, items: List[Dict]) -> Dict[str, Dict]:
    keys = []
    for it in items:
        tid = it.get('yes_token_id')
        if tid:
            keys.append(str(tid))
    if not keys:
        return {}
    res = {}
    vals = await asyncio.gather(*[r.get(k) for k in keys])
    for k, v in zip(keys, vals):
        if v:
            try:
                ob = json.loads(v)
                bids = sorted([{'price': float(x.get('price') or 0.0), 'size': float(x.get('size') or 0.0)} for x in (ob.get('bids') or [])], key=lambda x: x['price'], reverse=True)
                asks = sorted([{'price': float(x.get('price') or 0.0), 'size': float(x.get('size') or 0.0)} for x in (ob.get('asks') or [])], key=lambda x: x['price'])
                res[k] = {'platform': ob.get('platform'), 'bids': bids, 'asks': asks}
            except Exception:
                pass
    return res

def fee(platform: str, amount: float, price: float = 0.0) -> float:
    p = (platform or '').lower()
    if p == 'polymarket':
        return 0.001
    if p == 'opinion':
        val = amount * price * 0.08 * price * (1 - price) * 0.9
        return max(val, 0.5)
    if p == 'limitless':
        return 0.01 + amount * 0.007
    return 0.0

def merge_unique(a: List[float], b: List[float]) -> List[float]:
    res = []
    i = 0
    j = 0
    while i < len(a) or j < len(b):
        if i < len(a) and (j >= len(b) or a[i] < b[j]):
            res.append(a[i])
            i += 1
        elif j < len(b) and (i >= len(a) or b[j] < a[i]):
            res.append(b[j])
            j += 1
        else:
            res.append(a[i])
            i += 1
            j += 1
    return res

async def compute() -> List[Dict]:
    groups = load_groups()
    if not groups:
        return []
    if Redis is None:
        return []
    r = Redis.from_url(REDIS_URL, decode_responses=True)
    results: List[Dict] = []
    for (event, outcome), items in groups.items():
        obs = await load_orderbooks_for_group(r, items)
        if not obs:
            continue
        platforms = []
        for it in items:
            ytid = it.get('yes_token_id')
            ntid = it.get('no_token_id')
            if ytid and str(ytid) in obs:
                ob = obs[str(ytid)]
                platforms.append({
                    'platform': it.get('platform'),
                    'ytid': str(ytid),
                    'ntid': str(ntid),
                    'yes_ob': ob,
                    'no_ob': mirror_no_orderbook(ob)
                })
        best = None
        max_roi = float('-inf')
        n = len(platforms)
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                # First configuration: yes from a, no from b
                a = platforms[i]
                b = platforms[j]
                yes_asks = a['yes_ob']['asks']
                no_asks = b['no_ob']['asks']
                y_cum_sizes = []
                cum_s = 0.0
                for lvl in yes_asks:
                    if lvl['size'] > 0 and lvl['price'] > 0:
                        cum_s += lvl['size']
                        y_cum_sizes.append(cum_s)
                n_cum_sizes = []
                cum_s = 0.0
                for lvl in no_asks:
                    if lvl['size'] > 0 and lvl['price'] > 0:
                        cum_s += lvl['size']
                        n_cum_sizes.append(cum_s)
                if not y_cum_sizes or not n_cum_sizes:
                    continue
                max_q = min(y_cum_sizes[-1], n_cum_sizes[-1])
                if max_q <= 0:
                    continue
                break_qs = merge_unique(y_cum_sizes, n_cum_sizes)
                break_qs = [q for q in break_qs if q <= max_q and q > 0]
                if not break_qs:
                    continue
                # Incremental computation
                yes_ptr = 0
                yes_consumed = 0.0
                curr_yes_cost = 0.0
                no_ptr = 0
                no_consumed = 0.0
                curr_no_cost = 0.0
                curr_q = 0.0
                local_best_roi = float('-inf')
                local_best_q = 0.0
                local_best_profit = 0.0
                local_best_yes_avg = 0.0
                local_best_no_avg = 0.0
                local_best_sum = 0.0
                local_best_fees = 0.0
                for q in break_qs:
                    delta_q = q - curr_q
                    # Consume for yes
                    delta_remaining = delta_q
                    while delta_remaining > 0 and yes_ptr < len(yes_asks):
                        lvl = yes_asks[yes_ptr]
                        if lvl['size'] <= 0 or lvl['price'] <= 0:
                            yes_ptr += 1
                            continue
                        avail = lvl['size'] - yes_consumed
                        take = min(delta_remaining, avail)
                        curr_yes_cost += take * lvl['price']
                        yes_consumed += take
                        delta_remaining -= take
                        if yes_consumed == lvl['size']:
                            yes_ptr += 1
                            yes_consumed = 0.0
                    # Consume for no
                    delta_remaining = delta_q
                    while delta_remaining > 0 and no_ptr < len(no_asks):
                        lvl = no_asks[no_ptr]
                        if lvl['size'] <= 0 or lvl['price'] <= 0:
                            no_ptr += 1
                            continue
                        avail = lvl['size'] - no_consumed
                        take = min(delta_remaining, avail)
                        curr_no_cost += take * lvl['price']
                        no_consumed += take
                        delta_remaining -= take
                        if no_consumed == lvl['size']:
                            no_ptr += 1
                            no_consumed = 0.0
                    curr_q = q
                    if delta_remaining > 0:
                        continue
                    avg_yes = curr_yes_cost / curr_q if curr_q else 0.0
                    avg_no = curr_no_cost / curr_q if curr_q else 0.0
                    fee_a_val = fee(a['platform'], curr_yes_cost, avg_yes)
                    fee_b_val = fee(b['platform'], curr_no_cost, avg_no)
                    total_cost = curr_yes_cost + curr_no_cost + fee_a_val + fee_b_val
                    if total_cost <= 0:
                        continue
                    profit = q - total_cost
                    roi = profit / total_cost
                    if roi > local_best_roi:
                        local_best_roi = roi
                        local_best_q = q
                        local_best_profit = profit
                        local_best_yes_avg = curr_yes_cost / q if q > 0 else 0.0
                        local_best_no_avg = curr_no_cost / q if q > 0 else 0.0
                        local_best_sum = local_best_yes_avg + local_best_no_avg
                        local_best_fees = fee_a_val + fee_b_val
                if local_best_roi > max_roi:
                    max_roi = local_best_roi
                    best = {
                        'event': event,
                        'outcome': outcome,
                        'yes_platform': a['platform'],
                        'no_platform': b['platform'],
                        'yes_token_id': a['ytid'],
                        'no_token_id': b['ntid'],
                        'yes_avg': round(local_best_yes_avg, 6),
                        'no_avg': round(local_best_no_avg, 6),
                        'sum': round(local_best_sum, 6),
                        'qty': round(local_best_q, 6),
                        'yes_depth': local_best_q,
                        'no_depth': local_best_q,
                        'fees': round(local_best_fees, 6),
                        'profit': round(local_best_profit, 6),
                        'roi': round(local_best_roi, 6)
                    }

                # Second configuration: yes from b, no from a
                yes_asks = b['yes_ob']['asks']
                no_asks = a['no_ob']['asks']
                y_cum_sizes = []
                cum_s = 0.0
                for lvl in yes_asks:
                    if lvl['size'] > 0 and lvl['price'] > 0:
                        cum_s += lvl['size']
                        y_cum_sizes.append(cum_s)
                n_cum_sizes = []
                cum_s = 0.0
                for lvl in no_asks:
                    if lvl['size'] > 0 and lvl['price'] > 0:
                        cum_s += lvl['size']
                        n_cum_sizes.append(cum_s)
                if not y_cum_sizes or not n_cum_sizes:
                    continue
                max_q = min(y_cum_sizes[-1], n_cum_sizes[-1])
                if max_q <= 0:
                    continue
                break_qs = merge_unique(y_cum_sizes, n_cum_sizes)
                break_qs = [q for q in break_qs if q <= max_q and q > 0]
                if not break_qs:
                    continue
                # Incremental computation
                yes_ptr = 0
                yes_consumed = 0.0
                curr_yes_cost = 0.0
                no_ptr = 0
                no_consumed = 0.0
                curr_no_cost = 0.0
                curr_q = 0.0
                local_best_roi = float('-inf')
                local_best_q = 0.0
                local_best_profit = 0.0
                local_best_yes_avg = 0.0
                local_best_no_avg = 0.0
                local_best_sum = 0.0
                local_best_fees = 0.0
                for q in break_qs:
                    delta_q = q - curr_q
                    # Consume for yes
                    delta_remaining = delta_q
                    while delta_remaining > 0 and yes_ptr < len(yes_asks):
                        lvl = yes_asks[yes_ptr]
                        if lvl['size'] <= 0 or lvl['price'] <= 0:
                            yes_ptr += 1
                            continue
                        avail = lvl['size'] - yes_consumed
                        take = min(delta_remaining, avail)
                        curr_yes_cost += take * lvl['price']
                        yes_consumed += take
                        delta_remaining -= take
                        if yes_consumed == lvl['size']:
                            yes_ptr += 1
                            yes_consumed = 0.0
                    # Consume for no
                    delta_remaining = delta_q
                    while delta_remaining > 0 and no_ptr < len(no_asks):
                        lvl = no_asks[no_ptr]
                        if lvl['size'] <= 0 or lvl['price'] <= 0:
                            no_ptr += 1
                            continue
                        avail = lvl['size'] - no_consumed
                        take = min(delta_remaining, avail)
                        curr_no_cost += take * lvl['price']
                        no_consumed += take
                        delta_remaining -= take
                        if no_consumed == lvl['size']:
                            no_ptr += 1
                            no_consumed = 0.0
                    curr_q = q
                    if delta_remaining > 0:
                        continue
                    avg_yes = curr_yes_cost / curr_q if curr_q else 0.0
                    avg_no = curr_no_cost / curr_q if curr_q else 0.0
                    fee_a_val = fee(b['platform'], curr_yes_cost, avg_yes)
                    fee_b_val = fee(a['platform'], curr_no_cost, avg_no)
                    total_cost = curr_yes_cost + curr_no_cost + fee_a_val + fee_b_val
                    if total_cost <= 0:
                        continue
                    profit = q - total_cost
                    roi = profit / total_cost
                    if roi > local_best_roi:
                        local_best_roi = roi
                        local_best_q = q
                        local_best_profit = profit
                        local_best_yes_avg = curr_yes_cost / q if q > 0 else 0.0
                        local_best_no_avg = curr_no_cost / q if q > 0 else 0.0
                        local_best_sum = local_best_yes_avg + local_best_no_avg
                        local_best_fees = fee_a_val + fee_b_val
                if local_best_roi > max_roi:
                    max_roi = local_best_roi
                    best = {
                        'event': event,
                        'outcome': outcome,
                        'yes_platform': b['platform'],
                        'no_platform': a['platform'],
                        'yes_token_id': b['ytid'],
                        'no_token_id': a['ntid'],
                        'yes_avg': round(local_best_yes_avg, 6),
                        'no_avg': round(local_best_no_avg, 6),
                        'sum': round(local_best_sum, 6),
                        'qty': round(local_best_q, 6),
                        'yes_depth': local_best_q,
                        'no_depth': local_best_q,
                        'fees': round(local_best_fees, 6),
                        'profit': round(local_best_profit, 6),
                        'roi': round(local_best_roi, 6)
                    }
        if best and max_roi > 0:
            results.append(best)
    await r.close()
    return results

def main():
    res = asyncio.run(compute())
    print(json.dumps(res, indent=2, ensure_ascii=False))

if __name__ == '__main__':
    main()