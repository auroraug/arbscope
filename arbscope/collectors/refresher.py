import asyncio
import aiohttp
import json
import time
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
import logging
from datetime import datetime
import re
import os
import sys

from arbscope.core.database import get_conn, init_db, bulk_upsert_platform_data

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@dataclass
class PlatformConfig:
    name: str
    url: str
    base_params: Dict[str, Any]
    headers: Optional[Dict] = None
    limit: int = 20
    max_concurrent_requests: int = 20   # 每个平台最大并发请求数
    single_page_all: bool = False       # 是否一次请求获取全部


class UltraFastAPICrawler:
    def __init__(self):
        self.platform_configs = {}

    def setup_platforms(self):
        self.platform_configs = {
            "polymarket": PlatformConfig(
                name="polymarket",
                url="https://gamma-api.polymarket.com/events",
                base_params={
                    "limit": 200,
                    "volume_min": 50000,
                    "liquidity_min": 30000,
                    "include_template": "false",
                    "include_chat": "false",
                    "active": "true",
                    "closed": "false",
                    "exclude_tag_id": [64, 439, 1401, 51, 1164, 53, 596, 366, 144, 84, 101437],
                    "order": "volume",
                    "ascending": "false"
                },
                limit=200,
                single_page_all=False,  # 使用 offset 分页
                max_concurrent_requests=10  # Polymarket API 速度快，可高并发
            ),
            "opinion_proxy": PlatformConfig(
                name="opinion_proxy",
                url="https://proxy.opinion.trade:8443/api/bsc/api/v2/topic",
                base_params={
                    "labelId": "", "keywords": "", "sortBy": "3",
                    "chainId": "56", "status": "2", "isShow": "1",
                    "topicType": "2", "indicatorType": "0", "excludePin": "1",
                    "page": 1, "limit": 20
                },
                limit=20,
                max_concurrent_requests=30   # 实测可承受高并发
            ),
            "limitless": PlatformConfig(
                name="limitless",
                url="https://api.limitless.exchange/markets/active",
                base_params={"sortBy": "newest", "page": 1, "limit": 25},
                limit=25,
                max_concurrent_requests=40   # 无速率限制，可极高并发
            )
        }

    async def fetch(self, session: aiohttp.ClientSession, url: str, params: Dict) -> Optional[Dict]:
        try:
            async with session.get(url, params=params, timeout=20) as resp:
                if resp.status == 200:
                    return await resp.json()
                elif resp.status == 429:
                    await asyncio.sleep(1)
                    return None
                else:
                    logger.warning(f"HTTP {resp.status} on {url}")
                    return None
        except Exception as e:
            logger.debug(f"Fetch error: {e}")
            return None

    async def fetch_polymarket(self) -> List[Dict]:
        """获取Polymarket数据（使用 offset 分页，并发获取所有页面）"""
        config = self.platform_configs["polymarket"]
        all_data = []
        limit = config.limit  # 200
        max_pages = 10  # 最多获取10页（2000条数据）
        
        connector = aiohttp.TCPConnector(
            limit=config.max_concurrent_requests,
            limit_per_host=config.max_concurrent_requests,
            keepalive_timeout=30,
            force_close=False
        )
        
        async with aiohttp.ClientSession(connector=connector) as session:
            async def fetch_page(offset: int) -> List[Dict]:
                """获取单页数据"""
                params = {}
                for k, v in config.base_params.items():
                    if isinstance(v, list):
                        params[k] = v
                    else:
                        params[k] = v
                params["offset"] = offset
                
                data = await self.fetch(session, config.url, params)
                return data if isinstance(data, list) else []
            
            # 首先获取第一页以确定是否有数据
            first_page = await fetch_page(0)
            if not first_page:
                return []
            
            all_data.extend(first_page)
            
            # 如果第一页数据量等于 limit，可能还有更多数据，并发获取后续页面
            if len(first_page) >= limit:
                # 并发获取剩余页面 (offset=200, 400, 600, ...)
                offsets = [page_num * limit for page_num in range(1, max_pages)]
                tasks = [fetch_page(offset) for offset in offsets]
                
                results = await asyncio.gather(*tasks, return_exceptions=True)
                
                for i, result in enumerate(results):
                    if isinstance(result, Exception):
                        logger.error(f"Polymarket 分页异常: offset={offsets[i]}, error={result}")
                        continue
                    if result:
                        all_data.extend(result)
                        # 如果返回数据少于 limit，说明已到末页
                        if len(result) < limit:
                            break
                    else:
                        # 空数据，停止获取
                        break
        
        logger.info(f"Polymarket: 分页获取完成，共 {len(all_data)} 条数据")
        return all_data

    async def fetch_paginated(self, config: PlatformConfig) -> List[Dict]:
        all_data = []
        semaphore = asyncio.Semaphore(config.max_concurrent_requests)

        connector = aiohttp.TCPConnector(
            limit=100,              # 总连接数上限
            limit_per_host=50,      # 每个主机最大连接
            keepalive_timeout=60,
            force_close=False
        )

        async with aiohttp.ClientSession(connector=connector) as session:
            async def fetch_page(page_num: int):
                async with semaphore:
                    params = config.base_params.copy()
                    params["page"] = page_num
                    params["limit"] = config.limit
                    return await self.fetch(session, config.url, params)

            # 初始请求获取总页数或总数量（不同平台不同）
            first = await fetch_page(1)
            if not first:
                return []

            items = []
            if config.name == "limitless":
                items = first.get("data", [])
                total_markets = first.get("totalMarketsCount", 0)
                total_pages = (total_markets + config.limit - 1) // config.limit if total_markets else 1
            elif config.name == "opinion_proxy":
                items = first.get("result", {}).get("list", [])
                total = first.get("result", {}).get("total", 0)
                total_pages = (total + config.limit - 1) // config.limit if total else 1
            else:
                total_pages = 10  # fallback

            all_data.extend(items)

            if total_pages <= 1:
                return all_data

            # 并发拉取剩余所有页
            tasks = [
                fetch_page(page)
                for page in range(2, total_pages + 1)
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for result in results:
                if isinstance(result, Exception) or not result:
                    continue
                if config.name == "limitless":
                    all_data.extend(result.get("data", []))
                elif config.name == "opinion_proxy":
                    all_data.extend(result.get("result", {}).get("list", []))

        return all_data

    async def run(self) -> Dict[str, List[Dict]]:
        self.setup_platforms()
        start = time.time()

        # 并发启动三个平台任务
        polymarket_task = asyncio.create_task(self.fetch_polymarket())
        opinion_task = asyncio.create_task(self.fetch_paginated(self.platform_configs["opinion_proxy"]))
        limitless_task = asyncio.create_task(self.fetch_paginated(self.platform_configs["limitless"]))

        polymarket_data = await polymarket_task
        opinion_data = await opinion_task
        limitless_data = await limitless_task

        results = {
            "polymarket": polymarket_data,
            "opinion_proxy": opinion_data,
            "limitless": limitless_data
        }

        elapsed = time.time() - start
        total = sum(len(v) for v in results.values())
        logger.info(f"全平台数据获取完成！耗时 {elapsed:.2f}s，总记录 {total}")
        for p, d in results.items():
            logger.info(f"  {p}: {len(d)} 条")

        return results

    def process_and_save_results(self, results: Dict[str, List[Dict]]) -> Dict[str, int]:
        """
        处理并保存结果的新工作流（快速更新 outcomes 版本）：
        1. 获取的源数据写入 xxx_raw.json 作为备份
        2. 直接在内存中清洗数据
        3. 清洗后的数据写入 xxx_cleaned.json 作为备份
        4. 直接导入对应的数据库表
        
        注意：Opinion 需要读取 opinion_raw.json（因为 API 限制不重复获取市场数据）
        
        返回: 各平台导入的记录数
        """
        from arbscope.config import MARKETS_DIR
        os.makedirs(MARKETS_DIR, exist_ok=True)
        import_stats = {}
        
        # 获取数据库连接
        conn = get_conn()
        init_db(conn)
        
        try:
            # ========== Polymarket ==========
            poly_raw = results.get('polymarket', [])
            # 1. 写入 raw 备份
            with open(os.path.join(MARKETS_DIR, 'polymarket_raw.json'), 'w', encoding='utf-8') as f:
                json.dump(poly_raw, f, indent=2, ensure_ascii=False)
            # 2. 直接清洗（不读取文件）
            poly_clean = clean_polymarket(poly_raw)
            # 3. 写入 cleaned 备份
            with open(os.path.join(MARKETS_DIR, 'polymarket_cleaned.json'), 'w', encoding='utf-8') as f:
                json.dump(poly_clean, f, indent=2, ensure_ascii=False)
            # 4. 直接导入数据库
            poly_count = bulk_upsert_platform_data(conn, 'polymarket', poly_clean)
            import_stats['polymarket'] = poly_count
            logger.info(f"Polymarket: 清洗 {len(poly_clean)} 条，导入 {poly_count} 条")

            # ========== Opinion ==========
            # Opinion 特殊处理：由于 API 限制，outcomes 通过 opinion_proxy 获取
            # 但 markets 数据需要从 opinion_raw.json 读取（由 aggregate.py 生成）
            opinion_proxy_raw = results.get('opinion_proxy', [])
            
            # 1. 写入 outcomes raw 备份
            opinion_outcomes_raw = {'result': {'list': opinion_proxy_raw, 'total': len(opinion_proxy_raw)}}
            with open(os.path.join(MARKETS_DIR, 'opinion_outcomes_raw.json'), 'w', encoding='utf-8') as f:
                json.dump(opinion_outcomes_raw, f, indent=2, ensure_ascii=False)

            # 2. 读取 opinion_raw.json（这是唯一需要读取的文件）
            try:
                with open(os.path.join(MARKETS_DIR, 'opinion_raw.json'), 'r', encoding='utf-8') as f:
                    opinion_markets_raw = json.load(f)
                
                # 3. 清洗数据
                outcomes_dict = process_opinion_outcomes(opinion_proxy_raw)
                opinion_clean = clean_opinion(opinion_markets_raw['result'], outcomes_dict)
                
                # 4. 写入 cleaned 备份
                with open(os.path.join(MARKETS_DIR, 'opinion_cleaned.json'), 'w', encoding='utf-8') as f:
                    json.dump(opinion_clean, f, indent=2, ensure_ascii=False)
                
                # 5. 直接导入数据库
                opinion_count = bulk_upsert_platform_data(conn, 'opinion', opinion_clean)
                import_stats['opinion'] = opinion_count
                logger.info(f"Opinion: 清洗 {len(opinion_clean)} 条，导入 {opinion_count} 条")
            except FileNotFoundError:
                logger.warning("opinion_raw.json 不存在，跳过 Opinion 清洗。请先运行 aggregate.py 获取完整数据。")
                import_stats['opinion'] = 0

            # ========== Limitless ==========
            limitless_raw_data = results.get('limitless', [])
            
            # 1. 写入 raw 备份
            limitless_raw = {'data': limitless_raw_data, 'totalMarketsCount': len(limitless_raw_data)}
            with open(os.path.join(MARKETS_DIR, 'limitless_raw.json'), 'w', encoding='utf-8') as f:
                json.dump(limitless_raw, f, indent=2, ensure_ascii=False)
            
            # 2. 直接清洗（不读取文件）
            limitless_clean = clean_limitless(limitless_raw_data)
            
            # 3. 写入 cleaned 备份
            with open(os.path.join(MARKETS_DIR, 'limitless_cleaned.json'), 'w', encoding='utf-8') as f:
                json.dump(limitless_clean, f, indent=2, ensure_ascii=False)
            
            # 4. 直接导入数据库
            limitless_count = bulk_upsert_platform_data(conn, 'limitless', limitless_clean)
            import_stats['limitless'] = limitless_count
            logger.info(f"Limitless: 清洗 {len(limitless_clean)} 条，导入 {limitless_count} 条")
            
        finally:
            conn.close()
        
        return import_stats

def normalize_key(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())

def extract_by(text: str) -> str:
        s = (text or '')
        i = s.lower().find('by')
        return s[i+2:].strip() if i != -1 else ''

def clean_polymarket(raw_data: List[Dict]) -> List[Dict]:
    cleaned = []
    
    for event in raw_data:
        event_title = (event.get('title') or '').strip()
        if 'vs.' in event_title:
            continue
        event_slug = event.get('slug') or ''
        for market in event.get('markets', []) or []:
            if (market.get('active') is False or market.get('archived') is True):
                continue
            question = (market.get('question') or '').strip()
            if not question:
                continue
            outcome = (market.get('groupItemTitle') or '').strip()
            if not outcome:
                try:
                    outcomes = json.loads(market.get('outcomes', '["",""]'))
                    outcome = outcomes[0] if outcomes else 'Yes'
                except Exception:
                    outcome = 'Yes'
            by_sfx = extract_by(question)
            if by_sfx and outcome.lower() == 'yes':
                outcome = by_sfx
            try:
                prices = json.loads(market.get('outcomePrices', '[0,1]'))
                yes_price = float(prices[0])
                no_price = float(prices[1])
                token_ids = json.loads(market.get('clobTokenIds', '[null,null]'))
            except Exception:
                yes_price = 0.0
                no_price = 0.0
                token_ids = [None, None]
            cleaned.append({
                'event_title': event_title,
                'market_title': question,
                'outcome': outcome,
                'platform': 'Polymarket',
                'volume_usd': float(event.get('volumeNum', market.get('volumeNum', 0)) or 0),
                'liquidity_usd': float(market.get('liquidityClob', 0) or 0),
                'yes_price': yes_price,
                'no_price': no_price,
                'probability': round(yes_price * 100, 2),
                'end_date': (market.get('endDateIso') or '')[:10],
                'slug': market.get('slug') or '',
                'yesTokenId': token_ids[0],
                'noTokenId': token_ids[1],
                'outcome_id_native': market.get('questionID') or ''
            })
    return cleaned

def process_opinion_outcomes(outcomes_list: List[Dict]) -> Dict[str, Dict[str, float]]:
    outcomes_dict: Dict[str, Dict[str, float]] = {}
    for outcome in outcomes_list:
        child_list = outcome.get('childList')
        if not child_list:
            qid = outcome.get('questionId') or ''
            buy = float(outcome.get('yesBuyPrice') or 0.0)
            market = float(outcome.get('yesMarketPrice') or 0.0)
            yes_price = buy if buy > market else market
            no_price = float(outcome.get('noBuyPrice', 0.0) or 0.0)
            outcomes_dict[qid] = {'yes_price': yes_price, 'no_price': no_price}
        else:
            for child in child_list:
                child_qid = child.get('questionId') or ''
                buy = float(child.get('yesBuyPrice') or 0.0)
                market = float(child.get('yesMarketPrice') or 0.0)
                child_yes = buy if buy > market else market
                child_no = float(child.get('noBuyPrice', 0.0) or 0.0)
                outcomes_dict[child_qid] = {'yes_price': child_yes, 'no_price': child_no}
    return outcomes_dict

def clean_opinion(raw_markets_result: Dict, outcomes_dict: Dict[str, Dict[str, float]]) -> List[Dict]:
    cleaned: List[Dict] = []
    for market in raw_markets_result.get('list', []) or []:
        parent_title = market.get('marketTitle', '').replace('(12:00 ET)', '').strip()
        end_date = datetime.utcfromtimestamp(market.get('cutoffAt', 0) or 0).strftime('%Y-%m-%d') if market.get('cutoffAt') else ''
        qid = market.get('questionId') or ''
        prices = outcomes_dict.get(qid, {'yes_price': 0.0, 'no_price': 0.0})
        if market.get('childMarkets'):
            for child in market.get('childMarkets') or []:
                child_qid = child.get('questionId') or ''
                child_prices = outcomes_dict.get(child_qid, {'yes_price': 0.0, 'no_price': 0.0})
                # if child_prices['yes_price'] + child_prices['no_price'] < 0.1:
                #     continue
                child_end = datetime.utcfromtimestamp(child.get('cutoffAt', 0) or 0).strftime('%Y-%m-%d') if child.get('cutoffAt') else end_date
                cleaned.append({
                    'event_title': parent_title,
                    'market_title': parent_title,
                    'outcome': child.get('marketTitle') or '',
                    'platform': 'Opinion',
                    'volume_usd': float(child.get('volume', 0) or 0),
                    'liquidity_usd': 0,
                    'yes_price': child_prices['yes_price'],
                    'no_price': child_prices['no_price'],
                    'probability': round(child_prices['yes_price'] * 100, 2),
                    'end_date': child_end,
                    'slug': None,
                    'yesTokenId': child.get('yesTokenId'),
                    'noTokenId': child.get('noTokenId'),
                    'outcome_id_native': child_qid
                })
        else:
            # if prices['yes_price'] + prices['no_price'] < 0.1:
            #     continue
            outcome = 'Yes'
            by_sfx = extract_by(parent_title or '')
            if by_sfx and outcome.lower() == 'yes':
                outcome = by_sfx
            cleaned.append({
                'event_title': parent_title,
                'market_title': parent_title,
                'outcome': outcome,
                'platform': 'Opinion',
                'volume_usd': float(market.get('volume', 0) or 0),
                'liquidity_usd': 0,
                'yes_price': prices['yes_price'],
                'no_price': prices['no_price'],
                'probability': round(prices['yes_price'] * 100, 2),
                'end_date': end_date,
                'slug': None,
                'yesTokenId': market.get('yesTokenId'),
                'noTokenId': market.get('noTokenId'),
                'outcome_id_native': qid
            })
    return cleaned

def clean_limitless(raw_data: List[Dict]) -> List[Dict]:
    cleaned: List[Dict] = []
    for item in raw_data:
        event_title = re.sub(r'[^\x00-\x7F]+', '', (item.get('title') or '')).strip()
        if 'EPL' in event_title:
            continue
        exp = item.get('expirationDate') or ''
        if exp:
            try:
                end_date = datetime.strptime(exp.strip(), '%b %d, %Y').strftime('%Y-%m-%d')
            except Exception:
                end_date = (exp or '')[:10].replace(' ', '-')
        else:
            end_date = ''
        if 'above $' in event_title.lower() or 'price on' in event_title.lower():
            continue
        prices = item.get('prices', [0.0, 0.0]) or [0.0, 0.0]
        sum_prices = (prices[0] or 0.0) + (prices[1] or 0.0)
        if abs(sum_prices - 100) < 1:
            yes_price = (prices[0] or 0.0) / 100
            no_price = (prices[1] or 0.0) / 100
        elif abs(sum_prices - 1) < 0.01:
            yes_price = prices[0] or 0.0
            no_price = prices[1] or 0.0
        else:
            yes_price = 0.0
            no_price = 0.0
        volume = float(item.get('volume', 0) or 0) / 10 ** 6
        if volume == 0:
            continue
        if item.get('marketType') == 'group':
            for sub in item.get('markets', []) or []:
                sub_prices = sub.get('prices', [0.0, 0.0]) or [0.0, 0.0]
                tokens = sub.get('tokens') or {}
                yesTokenId = tokens.get('yes')
                noTokenId = tokens.get('no')
                sub_sum = (sub_prices[0] or 0.0) + (sub_prices[1] or 0.0)
                if abs(sub_sum - 100) < 1:
                    sub_yes = (sub_prices[0] or 0.0) / 100
                    sub_no = (sub_prices[1] or 0.0) / 100
                elif abs(sub_sum - 1) < 0.01:
                    sub_yes = sub_prices[0] or 0.0
                    sub_no = sub_prices[1] or 0.0
                else:
                    sub_yes = 0.0
                    sub_no = 0.0
                sub_volume = float(sub.get('volume', 0) or 0) / 10 ** 6
                if sub_volume == 0:
                    continue
                cleaned.append({
                    'event_title': event_title,
                    'market_title': event_title,
                    'outcome': sub.get('title') or '',
                    'platform': 'Limitless',
                    'volume_usd': sub_volume,
                    'liquidity_usd': float(item.get('liquidity', 0) or 0),
                    'yes_price': sub_yes,
                    'no_price': sub_no,
                    'probability': round(sub_yes * 100, 2),
                    'end_date': end_date,
                    'slug': sub.get('slug') or '',
                    'yesTokenId': yesTokenId,
                    'noTokenId': noTokenId,
                    'outcome_id_native': sub.get('conditionId') or ''
                })
        else:
            tokens = item.get('tokens') or {}
            yesTokenId = tokens.get('yes')
            noTokenId = tokens.get('no')
            outcome = 'Yes'
            by_sfx = extract_by(event_title)
            if by_sfx:
                outcome = by_sfx
            cleaned.append({
                'event_title': event_title,
                'market_title': event_title,
                'outcome': outcome,
                'platform': 'Limitless',
                'volume_usd': volume,
                'liquidity_usd': float(item.get('liquidity', 0) or 0),
                'yes_price': yes_price,
                'no_price': no_price,
                'probability': round(yes_price * 100, 2),
                'end_date': end_date,
                'slug': item.get('slug') or '',
                'yesTokenId': yesTokenId,
                'noTokenId': noTokenId,
                'outcome_id_native': item.get('conditionId') or ''
            })
    return cleaned

async def main():
    """快速更新 outcomes 数据的主函数"""
    start_time = time.time()
    
    crawler = UltraFastAPICrawler()
    results = await crawler.run()
    
    # 处理并保存结果（直接导入数据库）
    import_stats = crawler.process_and_save_results(results)
    
    # 统计信息
    total_imported = sum(import_stats.values())
    elapsed_time = time.time() - start_time
    
    logger.info(f"快速更新完成！总耗时: {elapsed_time:.2f}秒，总导入: {total_imported} 条")
    for platform, count in import_stats.items():
        logger.info(f"  {platform}: 导入 {count} 条")


if __name__ == "__main__":
    asyncio.run(main())

