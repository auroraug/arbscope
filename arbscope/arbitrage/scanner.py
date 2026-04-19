import sqlite3
import json
import sys
import os
import pandas as pd
import asyncio
import aiohttp
import time
from datetime import datetime, timedelta, timezone

# Try to import redis, handle if missing
try:
    from redis.asyncio import Redis
except ImportError:
    try:
        from redis import asyncio as Redis
    except ImportError:
        Redis = None

from arbscope.core.database import get_conn

# Configuration
REDIS_URL = "redis://localhost:6379"
CACHE_TTL = 600

def norm_o(x):
    return (x or '').strip().lower()

def valid_row(r):
    yp = float(r['yes_price'] or 0.0)
    np = float(r['no_price'] or 0.0)
    if yp == 0.0 and np == 0.0:
        return False
    ed = r['end_date']
    if ed:
        try:
            d = datetime.strptime(ed, '%Y-%m-%d').date()
            # Use UTC date for comparison
            now_utc = datetime.now(timezone.utc).date()
            if d < (now_utc - timedelta(days=1)):
                return False
        except Exception:
            pass
    return True

def get_arb_opportunities():
    conn = get_conn()
    
    # Required fields requested by user:
    # platform, outcome_id_native, slug, market_title, outcome_title, yes_token_id, no_token_id
    # Additional fields needed for calculation:
    # yes_price, no_price, end_date, event_key
    
    sql = """
    SELECT 
        platform, outcome_id_native, slug, market_title, outcome_title, 
        yes_token_id, no_token_id,
        yes_price, no_price, end_date, event_key
    FROM market_data
    WHERE event_key IS NOT NULL
    """
    
    try:
        df = pd.read_sql_query(sql, conn)
    except Exception as e:
        return []
    finally:
        conn.close()
    
    if df.empty:
        return []

    # Filter valid rows (not expired, prices exist)
    df = df[df.apply(valid_row, axis=1)]
    
    if df.empty:
        return []

    # Group by event_key and outcome_title
    grp = {}
    for _, r in df.iterrows():
        key = (r['event_key'], norm_o(r['outcome_title']))
        grp.setdefault(key, []).append(r)
        
    # Default threshold 2% (matches app.py default)
    threshold_pct = float(os.environ.get('THRESHOLD_PCT', '2'))
    max_cost = 1.0 - (threshold_pct / 100.0)
    
    results = []
    
    # Output fields whitelist
    out_fields = [
        'platform', 'outcome_id_native', 'slug', 
        'market_title', 'outcome_title', 
        'yes_token_id', 'no_token_id'
    ]

    for key, rows in grp.items():
        if len(rows) < 1:
            continue
            
        # Find best Yes (lowest price)
        sorted_yes = sorted(rows, key=lambda x: float(x['yes_price'] or 0.0))
        best_yes = sorted_yes[0]
        min_yes = float(best_yes['yes_price'] or 0.0)
        
        # Find best No (lowest price)
        sorted_no = sorted(rows, key=lambda x: float(x['no_price'] or 0.0))
        best_no = sorted_no[0]
        min_no = float(best_no['no_price'] or 0.0)
        
        cost_sum = min_yes + min_no
        
        if cost_sum > 0 and cost_sum <= max_cost:
            # Found arbitrage opportunity
            # Add both involved markets to results
            
            def extract(row):
                d = {k: row[k] for k in out_fields}
                return d
            
            results.append(extract(best_yes))
            results.append(extract(best_no))
            
    return results

async def fetch_polymarket(session, token_ids: list):
    url = "https://clob.polymarket.com/books"
    # Polymarket likely has a limit on token_ids per request, e.g., 20 or 50.
    # We'll chunk by 30 to be safe.
    chunk_size = 30
    results = {}
    
    for i in range(0, len(token_ids), chunk_size):
        chunk = token_ids[i:i + chunk_size]
        payload = [{"token_id": tid} for tid in chunk]
        try:
            async with session.post(url, json=payload) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    # Response is a list of orderbooks
                    if isinstance(data, list):
                        for ob in data:
                            asset_id = ob.get("asset_id")
                            if asset_id:
                                bids = [
                                    {"price": float(x.get("price", 0) or 0), "size": float(x.get("size", 0) or 0)}
                                    for x in (ob.get("bids") or [])
                                ]
                                asks = [
                                    {"price": float(x.get("price", 0) or 0), "size": float(x.get("size", 0) or 0)}
                                    for x in (ob.get("asks") or [])
                                ]
                                bids = sorted(bids, key=lambda x: x["price"], reverse=True)
                                asks = sorted(asks, key=lambda x: x["price"])
                                results[asset_id] = {"platform": "Polymarket", "bids": bids, "asks": asks}
                else:
                    print(f"Polymarket fetch failed: {resp.status}", file=sys.stderr)
        except Exception as e:
            print(f"Polymarket error: {e}", file=sys.stderr)
        
        # Rate limit
        await asyncio.sleep(0.3)
        
    return results

async def fetch_opinion(session, items: list):
    # items: list of dict {'question_id': ..., 'yes_token_id': ...}
    url_base = "https://proxy.opinion.trade:8443/api/bsc/api/v2/order/market/depth"
    results = {}
    
    # Concurrency limit
    sem = asyncio.Semaphore(10)
    
    async def fetch_one(item):
        qid = item['question_id']
        tid = item['yes_token_id']
        if not qid or not tid:
            return
            
        params = {
            "symbol_types": "0",
            "question_id": qid,
            "symbol": tid,
            "chainId": "56"
        }
        
        async with sem:
            try:
                async with session.get(url_base, params=params) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        if data.get("errno") == 0 and data.get("result"):
                            r = data["result"]
                            bids = [
                                {"price": float(x[0]), "size": float(x[1])}
                                for x in (r.get("bids") or [])
                                if isinstance(x, (list, tuple)) and len(x) >= 2
                            ]
                            asks = [
                                {"price": float(x[0]), "size": float(x[1])}
                                for x in (r.get("asks") or [])
                                if isinstance(x, (list, tuple)) and len(x) >= 2
                            ]
                            bids = sorted(bids, key=lambda x: x["price"], reverse=True)
                            asks = sorted(asks, key=lambda x: x["price"])
                            results[tid] = {"platform": "Opinion", "bids": bids, "asks": asks}
            except Exception as e:
                pass

    tasks = [fetch_one(item) for item in items]
    await asyncio.gather(*tasks)
    return results

async def fetch_limitless(session, items: list):
    # items: list of dict {'slug': ...}
    base_url = "https://api.limitless.exchange/markets/{}/orderbook"
    results = {}
    
    sem = asyncio.Semaphore(10)
    
    async def fetch_one(item):
        slug = item['slug']
        if not slug:
            return
            
        url = base_url.format(slug)
        async with sem:
            try:
                async with session.get(url) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        tid = data.get("tokenId")
                        if tid:
                            bids = [
                                {"price": float(x.get("price", 0) or 0), "size": float(x.get("size", 0) or 0) / 10**6}
                                for x in (data.get("bids") or [])
                            ]
                            asks = [
                                {"price": float(x.get("price", 0) or 0), "size": float(x.get("size", 0) or 0) / 10**6}
                                for x in (data.get("asks") or [])
                            ]
                            bids = sorted(bids, key=lambda x: x["price"], reverse=True)
                            asks = sorted(asks, key=lambda x: x["price"])
                            results[tid] = {"platform": "Limitless", "bids": bids, "asks": asks}
            except Exception as e:
                pass

    tasks = [fetch_one(item) for item in items]
    await asyncio.gather(*tasks)
    return results

async def main_async():
    # 1. Get Arb Opportunities
    opportunities = get_arb_opportunities()
    
    # Print to stdout for external consumption
    # print(json.dumps(opportunities, indent=2, ensure_ascii=False))
    
    if not opportunities:
        return

    if Redis is None:
        print("Redis module not found, skipping cache.", file=sys.stderr)
        return

    # 2. Group by platform
    poly_ids = set()
    opinion_items = []
    limitless_items = []
    
    for opp in opportunities:
        plat = (opp.get('platform') or '').lower()
        tid = opp.get('yes_token_id')
        
        if not tid and plat != 'limitless':
            continue
            
        if plat == 'polymarket':
            poly_ids.add(tid)
        elif plat == 'opinion':
            qid = opp.get('outcome_id_native') # mapped from query
            if qid and tid:
                opinion_items.append({'question_id': qid, 'yes_token_id': tid})
        elif plat == 'limitless':
            slug = opp.get('slug')
            if slug:
                limitless_items.append({'slug': slug})

    # 3. Fetch Orderbooks
    redis_client = Redis.from_url(REDIS_URL, decode_responses=True)
    
    async with aiohttp.ClientSession() as session:
        tasks = []
        if poly_ids:
            tasks.append(fetch_polymarket(session, list(poly_ids)))
        if opinion_items:
            tasks.append(fetch_opinion(session, opinion_items))
        if limitless_items:
            tasks.append(fetch_limitless(session, limitless_items))
            
        if not tasks:
            return
            
        results_list = await asyncio.gather(*tasks)
        
        # Flatten results
        all_orderbooks = {}
        for res in results_list:
            all_orderbooks.update(res)
            
        # 4. Store in Redis
        # Key: yesTokenId (which corresponds to yes_token_id)
        if all_orderbooks:
            pipe = redis_client.pipeline()
            for tid, ob_data in all_orderbooks.items():
                if tid and ob_data:
                    pipe.setex(str(tid), CACHE_TTL, json.dumps(ob_data))
            await pipe.execute()
            print(f"Cached {len(all_orderbooks)} orderbooks to Redis.", file=sys.stderr)
            
    await redis_client.close()

if __name__ == "__main__":
    asyncio.run(main_async())
