import asyncio
import aiohttp
import json
import time
from typing import Dict, List, Any, Optional
from dataclasses import dataclass
import logging
from datetime import datetime
import re
import os
import sys

from arbscope.core.database import get_conn, init_db, bulk_upsert_platform_data

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@dataclass
class PlatformConfig:
    name: str
    url: str
    params: Dict[str, Any]
    headers: Optional[Dict] = None
    limit: int = 20  # 每页限制
    max_concurrent: int = 10  # 最大并发请求数
    delay: float = 0  # 请求间延迟
    rate_limit: Optional[float] = None  # 速率限制（次/秒）
    requires_pagination: bool = True  # 是否需要分页

class OptimizedAPICrawler:
    def __init__(self, max_total_concurrent: int = 30):
        self.max_total_concurrent = max_total_concurrent
        self.platform_configs = {}
        
    def setup_platforms(self):
        """配置各平台参数"""
        self.platform_configs = {
            "polymarket": PlatformConfig(
                name="polymarket",
                url="https://gamma-api.polymarket.com/events",
                params={
                    "archived": "false",
                    "limit": 200,
                    "volume_min": 50000,
                    "liquidity_min": 30000,
                    "include_template": "false",
                    "include_chat": "false",
                    "active": "true",
                    "closed": "false",
                    "exclude_tag_id": [64, 439, 1401, 51, 1164, 53, 596, 366, 144, 84, 101437],
                    "order": "volume",
                    "ascending": "false",
                },
                limit=200,
                requires_pagination=True,  # Polymarket 使用 offset 分页
                max_concurrent=10  # Polymarket API 速度快，可高并发
            ),
            "opinion_api": PlatformConfig(
                name="opinion_api",
                url="https://openapi.opinion.trade/openapi/market",
                params={"status": "activated", "marketType": "2", "sortBy": "3"},
                headers={"apikey": "2yRQK0P38bsenMBBY5OIYCc6tdrdqtJK"},  # 替换为你的API密钥
                limit=20,
                max_concurrent=5,  # 保守并发数
                rate_limit=15,  # 15次/秒限制
                delay=0.07  # 确保不超过限制
            ),
            "opinion_proxy": PlatformConfig(
                name="opinion_proxy",
                url="https://proxy.opinion.trade:8443/api/bsc/api/v2/topic",
                params={
                    "labelId": "", "keywords": "", "sortBy": "3", 
                    "chainId": "56", "status": "2", "isShow": "1", 
                    "topicType": "2", "indicatorType": "0", "excludePin": "1"
                },
                limit=20,
                max_concurrent=10,
                delay=0.05
            ),
            "limitless": PlatformConfig(
                name="limitless",
                url="https://api.limitless.exchange/markets/active",
                params={"sortBy": "newest"},
                limit=25,
                max_concurrent=15,
                delay=0.03  # 无限制，可以快速请求
            )
        }
    
    async def fetch_with_rate_limit(self, session: aiohttp.ClientSession, 
                                   config: PlatformConfig, 
                                   params: Dict, 
                                   platform_tokens: Dict[str, Any]) -> Optional[Dict]:
        """带速率限制的请求"""
        platform_name = config.name
        
        # 处理Opinion API的速率限制
        if platform_name == "opinion_api" and config.rate_limit:
            current_time = time.time()
            tokens = platform_tokens.setdefault(platform_name, {
                'tokens': config.rate_limit,
                'last_refill': current_time
            })
            
            # 补充令牌
            time_passed = current_time - tokens['last_refill']
            tokens['tokens'] = min(
                config.rate_limit,
                tokens['tokens'] + time_passed * config.rate_limit
            )
            tokens['last_refill'] = current_time
            
            # 等待可用令牌
            if tokens['tokens'] < 1:
                wait_time = (1 - tokens['tokens']) / config.rate_limit
                await asyncio.sleep(wait_time)
                # 补充等待期间的令牌
                current_time = time.time()
                time_passed = current_time - tokens['last_refill']
                tokens['tokens'] = min(
                    config.rate_limit,
                    tokens['tokens'] + time_passed * config.rate_limit
                )
                tokens['last_refill'] = current_time
            
            # 消耗令牌
            tokens['tokens'] -= 1
        
        # 添加请求延迟
        if config.delay > 0:
            await asyncio.sleep(config.delay)
        
        try:
            async with session.get(
                config.url, 
                params=params, 
                headers=config.headers,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as response:
                if response.status == 200:
                    return await response.json()
                elif response.status == 429:  # 速率限制
                    logger.warning(f"{platform_name}: Rate limited, waiting...")
                    await asyncio.sleep(2)
                    return None
                else:
                    logger.error(f"{platform_name}: HTTP {response.status}")
                    return None
        except asyncio.TimeoutError:
            logger.warning(f"{platform_name}: Timeout")
            return None
        except Exception as e:
            logger.error(f"{platform_name}: {str(e)}")
            return None
    
    async def fetch_paginated_platform(self, config: PlatformConfig) -> List[Dict]:
        """获取需要分页的平台数据"""
        all_data = []
        page = 1
        has_more = True
        platform_tokens = {}
        
        connector = aiohttp.TCPConnector(limit=config.max_concurrent, force_close=True)
        
        async with aiohttp.ClientSession(connector=connector) as session:
            while has_more:
                # 创建当前页的并发请求任务
                tasks = []
                for _ in range(min(config.max_concurrent, 5)):  # 每轮最多5个并发
                    params = config.params.copy()
                    params["page"] = page
                    params["limit"] = config.limit
                    
                    # 处理数组参数（如polymarket的exclude_tag_id）
                    for key, value in params.items():
                        if isinstance(value, list):
                            params[key] = value  # aiohttp会自动处理列表
                    
                    task = self.fetch_with_rate_limit(session, config, params, platform_tokens)
                    tasks.append(task)
                    page += 1
                
                # 并发执行一批请求
                results = await asyncio.gather(*tasks, return_exceptions=True)
                
                # 处理结果
                batch_has_data = False
                for result in results:
                    if isinstance(result, Exception):
                        logger.error(f"请求异常: {result}")
                        continue
                    
                    if not result:
                        continue
                    
                    # 提取数据
                    if config.name == "limitless":
                        data_items = result.get("data", [])
                        total = result.get("totalMarketsCount", 0)
                        if total > 0 and len(all_data) >= total:
                            has_more = False
                            break
                    elif config.name == "opinion_api":
                        data_items = result.get("result", {}).get("list", [])
                    elif config.name == "opinion_proxy":
                        data_items = result.get("result", {}).get("list", [])
                    else:
                        data_items = []
                    
                    if data_items:
                        all_data.extend(data_items)
                        batch_has_data = True
                    
                    # 检查是否还有更多数据
                    if len(data_items) < config.limit:
                        has_more = False
                        break
                
                # 如果一批请求都没有数据，可能已到末尾
                if not batch_has_data:
                    has_more = False
        
        return all_data
    
    async def fetch_polymarket_paginated(self) -> List[Dict]:
        """获取Polymarket数据（使用 offset 分页，并发获取所有页面）"""
        config = self.platform_configs["polymarket"]
        all_data = []
        limit = config.limit  # 200
        max_pages = 10  # 最多获取10页（2000条数据）
        
        connector = aiohttp.TCPConnector(
            limit=config.max_concurrent,
            limit_per_host=config.max_concurrent,
            keepalive_timeout=30,
            force_close=False
        )
        
        async with aiohttp.ClientSession(connector=connector) as session:
            async def fetch_page(offset: int) -> List[Dict]:
                """获取单页数据"""
                params = {}
                for key, value in config.params.items():
                    if isinstance(value, list):
                        params[key] = value
                    else:
                        params[key] = value
                params["offset"] = offset
                
                try:
                    async with session.get(
                        config.url, 
                        params=params, 
                        timeout=aiohttp.ClientTimeout(total=30)
                    ) as response:
                        if response.status == 200:
                            data = await response.json()
                            return data if isinstance(data, list) else []
                        elif response.status == 429:
                            logger.warning(f"Polymarket: Rate limited at offset {offset}")
                            await asyncio.sleep(1)
                            return []
                        else:
                            logger.error(f"Polymarket: HTTP {response.status} at offset {offset}")
                            return []
                except asyncio.TimeoutError:
                    logger.warning(f"Polymarket: Timeout at offset {offset}")
                    return []
                except Exception as e:
                    logger.error(f"Polymarket: Error at offset {offset}: {e}")
                    return []
            
            # 首先获取第一页以确定是否有数据
            first_page = await fetch_page(0)
            if not first_page:
                return []
            
            all_data.extend(first_page)
            
            # 如果第一页数据量等于 limit，可能还有更多数据，并发获取后续页面
            if len(first_page) >= limit:
                # 并发获取剩余页面 (offset=200, 400, 600, ...)
                offsets = [offset * limit for offset in range(1, max_pages)]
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
    
    async def fetch_all_platforms_concurrently(self) -> Dict[str, List[Dict]]:
        """并发获取所有平台数据"""
        self.setup_platforms()
        results = {}
        
        # 同时启动所有平台的获取任务
        tasks = {}
        
        # Polymarket（最快，使用 offset 分页并发获取）
        if "polymarket" in self.platform_configs:
            tasks["polymarket"] = asyncio.create_task(self.fetch_polymarket_paginated())
        
        # Limitless（次快，无限制）
        if "limitless" in self.platform_configs:
            tasks["limitless"] = asyncio.create_task(
                self.fetch_paginated_platform(self.platform_configs["limitless"])
            )
        
        # Opinion Proxy（中等速度）
        if "opinion_proxy" in self.platform_configs:
            tasks["opinion_proxy"] = asyncio.create_task(
                self.fetch_paginated_platform(self.platform_configs["opinion_proxy"])
            )
        
        # Opinion API（最慢，有速率限制）
        if "opinion_api" in self.platform_configs:
            tasks["opinion_api"] = asyncio.create_task(
                self.fetch_paginated_platform(self.platform_configs["opinion_api"])
            )
        
        # 等待所有任务完成，设置超时时间
        for platform, task in tasks.items():
            try:
                results[platform] = await asyncio.wait_for(task, timeout=60)
                logger.info(f"{platform}: 获取到 {len(results[platform])} 条数据")
            except asyncio.TimeoutError:
                logger.error(f"{platform}: 获取超时")
                results[platform] = []
            except Exception as e:
                logger.error(f"{platform}: 获取失败 - {str(e)}")
                results[platform] = []
        
        return results
    
    def process_and_save_results(self, results: Dict[str, List[Dict]]) -> Dict[str, int]:
        """
        处理并保存结果的新工作流：
        1. 获取的源数据写入 xxx_raw.json 作为备份（不读取）
        2. 直接在内存中清洗数据
        3. 清洗后的数据写入 xxx_cleaned.json 作为备份
        4. 直接导入对应的数据库表
        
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
            poly_raw = results.get('polymarket') or []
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
            opinion_api_raw = results.get('opinion_api') or []
            opinion_proxy_raw = results.get('opinion_proxy') or []
            
            # 1. 写入 raw 备份（两个数据源）
            opinion_markets_raw = {'result': {'list': opinion_api_raw, 'total': len(opinion_api_raw)}}
            with open(os.path.join(MARKETS_DIR, 'opinion_raw.json'), 'w', encoding='utf-8') as f:
                json.dump(opinion_markets_raw, f, indent=2, ensure_ascii=False)
            
            opinion_outcomes_raw = {'result': {'list': opinion_proxy_raw, 'total': len(opinion_proxy_raw)}}
            with open(os.path.join(MARKETS_DIR, 'opinion_outcomes_raw.json'), 'w', encoding='utf-8') as f:
                json.dump(opinion_outcomes_raw, f, indent=2, ensure_ascii=False)
            
            # 2. 直接清洗（不读取文件）
            outcomes_dict = process_opinion_outcomes(opinion_proxy_raw)
            opinion_clean = clean_opinion(opinion_markets_raw['result'], outcomes_dict)
            
            # 3. 写入 cleaned 备份
            with open(os.path.join(MARKETS_DIR, 'opinion_cleaned.json'), 'w', encoding='utf-8') as f:
                json.dump(opinion_clean, f, indent=2, ensure_ascii=False)
            
            # 4. 直接导入数据库
            opinion_count = bulk_upsert_platform_data(conn, 'opinion', opinion_clean)
            import_stats['opinion'] = opinion_count
            logger.info(f"Opinion: 清洗 {len(opinion_clean)} 条，导入 {opinion_count} 条")
            
            # ========== Limitless ==========
            limitless_raw_data = results.get('limitless') or []
            
            # 1. 写入 raw 备份
            raw_limitless = {'data': limitless_raw_data, 'totalMarketsCount': len(limitless_raw_data)}
            with open(os.path.join(MARKETS_DIR, 'limitless_raw.json'), 'w', encoding='utf-8') as f:
                json.dump(raw_limitless, f, indent=2, ensure_ascii=False)
            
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
            # 仅保留 active=true 且 archived=false 的市场
            if (market.get("active") is False or market.get("archived") is True):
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
        qid = outcome.get('questionId') or ''
        child_list = outcome.get('childList')
        if not child_list:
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
        market_title = re.sub(r'[^\x00-\x7F]+', '', (item.get('title') or '')).strip()
        # 如果market_title里含'by'且by后面跟时间或日期，则event_title=仅删除日期或时间字符串的market_title
        event_title = re.sub(r'\bby\s+[\w\s,]+\d{4}\??$', '?', market_title).strip()
        if 'EPL' in market_title:
            continue
        exp = item.get('expirationDate') or ''
        if exp:
            try:
                end_date = datetime.strptime(exp.strip(), '%b %d, %Y').strftime('%Y-%m-%d')
            except Exception:
                end_date = (exp or '')[:10].replace(' ', '-')
        else:
            end_date = ''
        if 'above $' in market_title.lower() or 'price on' in market_title.lower():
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
                sub_tokens = sub.get('tokens') or {}
                sub_yesTokenId = sub_tokens.get('yes')
                sub_noTokenId = sub_tokens.get('no')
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
                    'market_title': market_title,
                    'outcome': sub.get('title') or '',
                    'platform': 'Limitless',
                    'volume_usd': sub_volume,
                    'liquidity_usd': float(item.get('liquidity', 0) or 0),
                    'yes_price': sub_yes,
                    'no_price': sub_no,
                    'probability': round(sub_yes * 100, 2),
                    'end_date': end_date,
                    'slug': sub.get('slug') or '',
                    'yesTokenId': sub_yesTokenId,
                    'noTokenId': sub_noTokenId,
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
                'market_title': market_title,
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
    """主函数"""
    start_time = time.time()
    
    crawler = OptimizedAPICrawler(max_total_concurrent=30)
    
    logger.info("开始获取多平台数据...")
    results = await crawler.fetch_all_platforms_concurrently()
    
    # 处理并保存结果（直接导入数据库）
    import_stats = crawler.process_and_save_results(results)
    
    # 统计信息
    total_records = sum(len(data) for data in results.values())
    total_imported = sum(import_stats.values())
    elapsed_time = time.time() - start_time
    
    logger.info(f"数据获取完成！")
    logger.info(f"总耗时: {elapsed_time:.2f}秒")
    logger.info(f"总获取记录数: {total_records}")
    logger.info(f"总导入记录数: {total_imported}")
    
    for platform, data in results.items():
        imported = import_stats.get(platform.replace('_api', '').replace('_proxy', ''), 0)
        logger.info(f"  {platform}: 获取 {len(data)} 条，导入 {imported} 条")

if __name__ == "__main__":
    # 设置事件循环策略（Windows可能需要）
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("用户中断")
