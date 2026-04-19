import sys
import json
import asyncio

try:
    from redis.asyncio import Redis
except Exception:
    try:
        from redis import asyncio as Redis
    except Exception:
        Redis = None

REDIS_URL = "redis://localhost:6379"

def fmt_row(p, s):
    return f"{p:>8.4f}  {s:>12.4f}"

def mirror_no(ob):
    bids = ob.get("bids") or []
    asks = ob.get("asks") or []
    no_bids = [{"price": 1 - float(x.get("price", 0) or 0), "size": float(x.get("size", 0) or 0)} for x in asks]
    no_asks = [{"price": 1 - float(x.get("price", 0) or 0), "size": float(x.get("size", 0) or 0)} for x in bids]
    no_bids = sorted(no_bids, key=lambda x: x["price"], reverse=True)
    no_asks = sorted(no_asks, key=lambda x: x["price"])
    return {"bids": no_bids, "asks": no_asks}

def build_block(platform, market_title, yes_ob):
    """Build display block with market_title instead of tokenId"""
    no_ob = mirror_no(yes_ob)
    lines = []
    # Use market_title, truncate if too long
    display_title = market_title or "Unknown"
    if len(display_title) > 40:
        display_title = display_title[:37] + "..."
    title = f"【{platform}】{display_title}"
    lines.append(title)
    lines.append("YES ASKS                    NO ASKS")
    ya = (yes_ob.get("asks", []) or [])[:10]
    na = (no_ob.get("asks", []) or [])[:10]
    ya = list(reversed(ya))
    na = list(reversed(na))
    max_asks = max(len(ya), len(na))
    for i in range(max_asks):
        left = fmt_row(float(ya[i]["price"]), float(ya[i]["size"])) if i < len(ya) else " " * 22
        right = fmt_row(float(na[i]["price"]), float(na[i]["size"])) if i < len(na) else " " * 22
        lines.append(f"{left}   {right}")
    lines.append("YES BIDS                    NO BIDS")
    yb = (yes_ob.get("bids", []) or [])[:10]
    nb = (no_ob.get("bids", []) or [])[:10]
    max_bids = max(len(yb), len(nb))
    for i in range(max_bids):
        left = fmt_row(float(yb[i]["price"]), float(yb[i]["size"])) if i < len(yb) else " " * 22
        right = fmt_row(float(nb[i]["price"]), float(nb[i]["size"])) if i < len(nb) else " " * 22
        lines.append(f"{left}   {right}")
    return lines

def build_structured_ob(platform, market_title, outcome, yes_ob):
    """Build structured orderbook data for JSON output"""
    no_ob = mirror_no(yes_ob)
    return {
        "platform": platform,
        "market_title": market_title or "Unknown",
        "outcome": outcome or "",
        "yes_asks": (yes_ob.get("asks", []) or [])[:10],
        "yes_bids": (yes_ob.get("bids", []) or [])[:10],
        "no_asks": (no_ob.get("asks", []) or [])[:10],
        "no_bids": (no_ob.get("bids", []) or [])[:10]
    }

async def fetch_orderbooks_json(tid1, tid2, title1="", title2="", outcome=""):
    """Fetch orderbooks and return structured JSON data"""
    if Redis is None:
        return {"error": "redis module not available"}
    r = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        val_a, val_b = await asyncio.gather(r.get(str(tid1)), r.get(str(tid2)))
    finally:
        await r.close()
    
    result = {"orderbooks": []}
    
    if val_a:
        ob_a = json.loads(val_a)
        platform_a = ob_a.get("platform") or "Unknown"
        result["orderbooks"].append(build_structured_ob(platform_a, title1, outcome, ob_a))
    
    if val_b:
        ob_b = json.loads(val_b)
        platform_b = ob_b.get("platform") or "Unknown"
        result["orderbooks"].append(build_structured_ob(platform_b, title2, outcome, ob_b))
    
    if not result["orderbooks"]:
        result["error"] = "No orderbook data found"
    
    return result

async def fetch_and_show(ids, titles=None):
    """Legacy text-based output"""
    if Redis is None:
        print("redis module not available")
        return
    r = Redis.from_url(REDIS_URL, decode_responses=True)
    titles = titles or []
    if len(ids) == 0:
        await r.close()
        return
    if len(ids) == 1:
        tid = ids[0]
        title = titles[0] if titles else tid
        val = await r.get(str(tid))
        if not val:
            print(f"{tid}: not found")
            await r.close()
            return
        ob = json.loads(val)
        platform = ob.get("platform") or "Unknown"
        block = build_block(platform, title, ob)
        for line in block:
            print(line)
        await r.close()
        return
    tid_a = ids[0]
    tid_b = ids[1]
    title_a = titles[0] if len(titles) > 0 else "Unknown"
    title_b = titles[1] if len(titles) > 1 else "Unknown"
    val_a, val_b = await asyncio.gather(r.get(str(tid_a)), r.get(str(tid_b)))
    await r.close()
    if not val_a and not val_b:
        print("not found")
        return
    block_a = []
    block_b = []
    if val_a:
        ob_a = json.loads(val_a)
        platform_a = ob_a.get("platform") or "Unknown"
        block_a = build_block(platform_a, title_a, ob_a)
    if val_b:
        ob_b = json.loads(val_b)
        platform_b = ob_b.get("platform") or "Unknown"
        block_b = build_block(platform_b, title_b, ob_b)
    width_a = max((len(x) for x in block_a), default=0) + 4
    max_rows = max(len(block_a), len(block_b))
    for i in range(max_rows):
        la = block_a[i] if i < len(block_a) else ""
        lb = block_b[i] if i < len(block_b) else ""
        print(la.ljust(width_a) + lb)

def main():
    # Parse args: --json for JSON output, --title1 and --title2 for market titles
    args = sys.argv[1:]
    json_mode = "--json" in args
    args = [a for a in args if not a.startswith("--")]
    
    # Parse titles from env or default
    import os
    title1 = os.environ.get("OB_TITLE1", "")
    title2 = os.environ.get("OB_TITLE2", "")
    outcome = os.environ.get("OB_OUTCOME", "")
    
    if not args:
        print("usage: python3 ob_view.py <yesTokenId> [yesTokenId]")
        print("  env: OB_TITLE1, OB_TITLE2 for market titles, OB_OUTCOME for outcome")
        print("  --json for structured JSON output")
        return
    
    if json_mode and len(args) >= 2:
        result = asyncio.run(fetch_orderbooks_json(args[0], args[1], title1, title2, outcome))
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        asyncio.run(fetch_and_show(args, [title1, title2] if title1 or title2 else None))

if __name__ == "__main__":
    main()
