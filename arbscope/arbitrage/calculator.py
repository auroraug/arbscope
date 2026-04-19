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

def load_groups(threshold_pct: float = 2.0) -> Dict[Tuple[str, str], List[Dict]]:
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
    max_cost = 1.0 - (threshold_pct / 100.0)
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
        if (min_yes + min_no) <= max_cost:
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

def avg_cost_from_asks(asks: List[Dict], qty: float) -> Tuple[float, float, float]:
    remaining = qty
    total_cost = 0.0
    depth = 0.0
    for lvl in asks:
        p = float(lvl.get('price') or 0.0)
        s = float(lvl.get('size') or 0.0)
        if s <= 0 or p <= 0:
            continue
        take = s if remaining > s else remaining
        total_cost += p * take
        depth += take
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        return 0.0, 0.0, depth
    avg = total_cost / qty
    return avg, total_cost, depth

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
        val = amount * price * (1 - price) * 0.9
        return max(val, 0.5)
    if p == 'limitless':
        return 0.01 + amount * 0.0025
    return 0.0

async def compute(threshold_pct: float = 2.0, qty: float = 100.0) -> List[Dict]:
    groups = load_groups(threshold_pct)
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
        max_profit = -1e9
        max_cost = 1.0 - (threshold_pct / 100.0)
        n = len(platforms)
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                a = platforms[i]
                b = platforms[j]
                ay, ay_cost, ay_depth = avg_cost_from_asks(a['yes_ob']['asks'], qty)
                bn, bn_cost, bn_depth = avg_cost_from_asks(b['no_ob']['asks'], qty)
                if ay_depth < qty or bn_depth < qty:
                    continue
                s = ay + bn
                if s >= max_cost:
                    continue
                fee_a = fee(a['platform'], ay_cost, ay)
                fee_b = fee(b['platform'], bn_cost, bn)
                profit = qty - (ay_cost + bn_cost) - (fee_a + fee_b)
                if profit > max_profit:
                    max_profit = profit
                    best = {
                        'event': event,
                        'outcome': outcome,
                        'yes_platform': a['platform'],
                        'no_platform': b['platform'],
                        'yes_token_id': a['ytid'],
                        'no_token_id': b['ntid'],
                        'yes_avg': round(ay, 6),
                        'no_avg': round(bn, 6),
                        'sum': round(s, 6),
                        'qty': qty,
                        'yes_depth': ay_depth,
                        'no_depth': bn_depth,
                        'fees': round(fee_a + fee_b, 6),
                        'profit': round(profit, 6)
                    }
                ay2, ay2_cost, ay2_depth = avg_cost_from_asks(a['no_ob']['asks'], qty)
                bn2, bn2_cost, bn2_depth = avg_cost_from_asks(b['yes_ob']['asks'], qty)
                if ay2_depth < qty or bn2_depth < qty:
                    continue
                s2 = ay2 + bn2
                if s2 >= max_cost:
                    continue
                fee_a2 = fee(a['platform'], ay2_cost, ay2)
                fee_b2 = fee(b['platform'], bn2_cost, bn2)
                profit2 = qty - (ay2_cost + bn2_cost) - (fee_a2 + fee_b2)
                if profit2 > max_profit:
                    max_profit = profit2
                    best = {
                        'event': event,
                        'outcome': outcome,
                        'yes_platform': b['platform'],
                        'no_platform': a['platform'],
                        'yes_token_id': b['ytid'],
                        'no_token_id': a['ntid'],
                        'yes_avg': round(bn2, 6),
                        'no_avg': round(ay2, 6),
                        'sum': round(s2, 6),
                        'qty': qty,
                        'yes_depth': bn2_depth,
                        'no_depth': ay2_depth,
                        'fees': round(fee_a2 + fee_b2, 6),
                        'profit': round(profit2, 6)
                    }
        if best:
            results.append(best)
    await r.close()
    return results

def main():
    threshold = float(os.environ.get('ARBITRAGE_THRESHOLD_PCT', '1'))
    qty = float(os.environ.get('ARBITRAGE_QTY', '5000'))
    res = asyncio.run(compute(threshold, qty))
    print(json.dumps(res, indent=2, ensure_ascii=False))

if __name__ == '__main__':
    main()

