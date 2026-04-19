"""
BNB Chain USDT OrderFilled Event Monitor
监听 0x5F45344126D6488025B0b84A3A8189F2487a7246 地址的 USDT 交易
解析 OrderFilled 事件，输出 taker/maker 成交信息
"""

import asyncio
import logging
import sqlite3
import threading
import os
from web3 import Web3
from web3.exceptions import BlockNotFound
from typing import Set, Optional, Tuple
from dataclasses import dataclass
from decimal import Decimal
import argparse
import requests
import time

from arbscope.config import DB_PATH

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# 常量配置
DEFAULT_RPC = "https://bsc-rpc.publicnode.com"
SECOND_RPC = "https://bsc-dataseed.binance.org"
USDT_ADDRESS = "0x55d398326f99059fF775485246999027B3197955"
MONITORED_ADDRESS = "0x5F45344126D6488025B0b84A3A8189F2487a7246"
ORDER_FILLED_TOPIC = "0xd0a08e8c493f9c94f29311604c9de1b4e8c8d4c06bd0c789af57f2d65bfec0f6"

# USDT Transfer 事件 topic
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

# Asset ID 黑名单 - 手动添加需要过滤的 Asset ID
# 如果交易的任一 Asset ID 在此列表中，则不输出
ASSET_BLACKLIST: Set[int] = {
    # 示例：添加需要过滤的 Asset ID
    # 3147854299820576084931824184801355094029778863883120658967895026009448283728,
    110579765497366376964070340949832390764049806040120749597043070507391954636349,
    95920491885957277058977027192415689900363358329348336679511776397342694583722
}

# ============ 事件计数器 (带定时清除) ============
# 清除间隔配置 (秒)，可通过环境变量 EVENT_COUNT_CLEAR_INTERVAL 自定义
_CLEAR_INTERVAL_SECONDS = int(os.environ.get('EVENT_COUNT_CLEAR_INTERVAL', 180))

_event_count = {}
_event_count_lock = threading.Lock()
_clear_timer: Optional[threading.Timer] = None


def _clear_event_count():
    """定时清除 _event_count 字典"""
    global _clear_timer
    with _event_count_lock:
        if _event_count:
            logger.info(f"[定时清除] 清除 {len(_event_count)} 个事件计数")
            _event_count.clear()
    # 重新启动定时器
    _start_clear_timer()


def _start_clear_timer():
    """启动定时清除器"""
    global _clear_timer
    _clear_timer = threading.Timer(_CLEAR_INTERVAL_SECONDS, _clear_event_count)
    _clear_timer.daemon = True  # 设为守护线程，主程序退出时自动结束
    _clear_timer.start()
    logger.debug(f"[定时清除] 定时器已启动，间隔 {_CLEAR_INTERVAL_SECONDS} 秒")


def _stop_clear_timer():
    """停止定时清除器"""
    global _clear_timer
    if _clear_timer is not None:
        _clear_timer.cancel()
        _clear_timer = None
        logger.debug("[定时清除] 定时器已停止")


def set_clear_interval(seconds: int):
    """
    动态修改清除间隔
    
    Args:
        seconds: 新的清除间隔（秒）
    """
    global _CLEAR_INTERVAL_SECONDS
    _CLEAR_INTERVAL_SECONDS = seconds
    # 重启定时器以应用新间隔
    _stop_clear_timer()
    _start_clear_timer()
    logger.info(f"[定时清除] 间隔已更新为 {seconds} 秒")


def clear_event_count_now():
    """立即手动清除事件计数"""
    with _event_count_lock:
        count = len(_event_count)
        _event_count.clear()
        logger.info(f"[手动清除] 已清除 {count} 个事件计数")


# 模块加载时自动启动定时清除器
_start_clear_timer()


def track(event, outcome):
    """追踪事件计数（线程安全）"""
    k = hash((event, outcome))
    with _event_count_lock:
        _event_count[k] = _event_count.get(k, 0) + 1
        return _event_count[k]

def clear_count(event, outcome):
    """清除指定事件计数（线程安全）"""
    k = hash((event, outcome))
    with _event_count_lock:
        if k in _event_count:
            del _event_count[k]
            logger.info(f"[清除计数] 已清除事件 {event} {outcome} 的计数")

def send_emergency_alert():
    message="opinion启动!!"
    url = "https://api.pushover.net/1/messages.json"
    payload = {
        "token": "av8rdtdoz3arsgq8bs7c13dqgmg8e8",      # Application 的 token
        "user": "uoo2bbithfkrmb41ayzt9qn56vyx4o",        # 你的用户 key
        "message": message,
        "title": "【紧急告警】",
        "priority": 2,                  # 必须是 2 才会重复
        "retry": 30,                    # 每 30 秒重发一次（最小 30）
        "expire": 3600,                 # 最多重复 1 小时（3600秒），可设更长 max 10800
        "sound": "persistent",          # 或 "siren"、"alien" 等很吵的音效（推荐persistent 长音）
        # 可选： "tags": "warning,sos" 加图标
    }

    response = requests.post(url, data=payload)
    if response.status_code == 200:
        receipt = response.json().get("receipt")
        print(f"紧急告警已发送！Receipt: {receipt} （可用来查是否确认）")
        # 如果需要，你可以轮询这个 receipt 检查是否已被 acknowledge
    else:
        print("发送失败:", response.text)

@dataclass
class OrderInfo:
    """订单成交信息"""
    tx_hash: str
    block_number: int
    role: str  # 'taker' 或 'maker'
    side: str  # 'buy' 或 'sell'
    address: str
    asset_id: int
    shares: Decimal
    usdt_amount: Decimal
    fee: Decimal
    price: Decimal


class OrderFilledMonitor:
    def __init__(self, rpc_url: str = DEFAULT_RPC, threshold_usdt: float = 0.0,
                 price_filter: float = None, enable_price_filter: bool = False, alert: bool = False):
        """
        初始化监控器
        
        Args:
            rpc_url: RPC 节点地址
            threshold_usdt: USDT 金额阈值，只输出 taker 成交金额大于此阈值的交易
            price_filter: 价格过滤值 (例如 0.8 表示只输出 0.2-0.8 区间的价格)
            enable_price_filter: 是否启用价格过滤
        """
        self.w3 = Web3(Web3.HTTPProvider(rpc_url))
        self.threshold = Decimal(str(threshold_usdt))
        self.processed_txs: Set[str] = set()  # 已处理的交易哈希
        self._lock = asyncio.Lock()
        
        # 价格过滤配置
        self.enable_price_filter = enable_price_filter
        self.alert = alert
        if price_filter is not None:
            self.price_max = Decimal(str(price_filter))
            self.price_min = Decimal('1') - self.price_max
        else:
            self.price_max = Decimal('1')
            self.price_min = Decimal('0')
        
        if not self.w3.is_connected():
            logger.warning(f"无法连接到 RPC: {rpc_url}，尝试备用 RPC")
            self.w3 = Web3(Web3.HTTPProvider(SECOND_RPC))
            if not self.w3.is_connected():
                raise ConnectionError("无法连接到任何 RPC 节点")
        
        logger.info(f"已连接到 RPC，当前区块: {self.w3.eth.block_number}")
        logger.info(f"USDT 金额阈值 (仅 Taker): {self.threshold} USDT")
        if self.enable_price_filter:
            logger.info(f"价格过滤: {self.price_min:.4f} - {self.price_max:.4f}")
        logger.info(f"Asset 黑名单数量: {len(ASSET_BLACKLIST)}")
        logger.info(f"启用告警: {self.alert}")

    def _decode_order_data(self, data: str) -> dict:
        """
        解码 OrderFilled 事件的 data 字段
        
        Data 结构 (5 个 uint256):
        - makerAssetId (32 bytes)
        - takerAssetId (32 bytes)
        - makerAmountFilled (32 bytes)
        - takerAmountFilled (32 bytes)
        - fee (32 bytes)
        """
        # 移除 0x 前缀
        data_hex = data[2:] if data.startswith('0x') else data
        
        # 每个 uint256 是 64 个十六进制字符 (32 bytes)
        if len(data_hex) < 320:  # 5 * 64
            logger.warning(f"Data 长度不足: {len(data_hex)}")
            return None
        
        try:
            maker_asset_id = int(data_hex[0:64], 16)
            taker_asset_id = int(data_hex[64:128], 16)
            maker_amount_filled = int(data_hex[128:192], 16)
            taker_amount_filled = int(data_hex[192:256], 16)
            fee = int(data_hex[256:320], 16)
            
            return {
                'makerAssetId': maker_asset_id,
                'takerAssetId': taker_asset_id,
                'makerAmountFilled': Decimal(maker_amount_filled) / Decimal(10**18),
                'takerAmountFilled': Decimal(taker_amount_filled) / Decimal(10**18),
                'fee': Decimal(fee) / Decimal(10**18)
            }
        except Exception as e:
            logger.error(f"解码 data 失败: {e}")
            return None

    def _parse_taker_order(self, log: dict, decoded: dict) -> OrderInfo:
        """
        解析 taker (主动成交) 订单
        
        主动成交:
        - Topics 2: taker address
        - Topics 3: 0x5F45344126D6488025B0b84A3A8189F2487a7246
        
        若 makerAssetId == 0: market buy
        否则: market sell
        """
        taker_address = '0x' + log['topics'][2].hex()[-40:]
        
        if decoded['makerAssetId'] == 0:
            # Market Buy: taker 用 makerAmountFilled USDT 买入 takerAssetId
            side = 'buy'
            asset_id = decoded['takerAssetId']
            shares = decoded['takerAmountFilled']
            usdt_amount = decoded['makerAmountFilled']
            # 价格 = makerAmountFilled / takerAmountFilled
            price = usdt_amount / shares if shares > 0 else Decimal(0)
        else:
            # Market Sell: taker 卖出 makerAmountFilled shares，收到 (takerAmountFilled - fee) USDT
            side = 'sell'
            asset_id = decoded['makerAssetId']
            shares = decoded['makerAmountFilled']
            usdt_amount = decoded['takerAmountFilled'] - decoded['fee']
            # 价格 = takerAmountFilled / makerAmountFilled
            price = decoded['takerAmountFilled'] / shares if shares > 0 else Decimal(0)
        
        return OrderInfo(
            tx_hash=log['transactionHash'].hex(),
            block_number=log['blockNumber'],
            role='taker',
            side=side,
            address=taker_address,
            asset_id=asset_id,
            shares=shares,
            usdt_amount=usdt_amount,
            fee=decoded['fee'],
            price=price
        )

    def _parse_maker_order(self, log: dict, decoded: dict) -> OrderInfo:
        """
        解析 maker (被动成交) 订单
        
        被动成交:
        - Topics 2: maker address
        - Topics 3: taker address
        
        若 makerAssetId == 0: buy (限价买单被成交)
        否则: sell (限价卖单被成交)
        """
        maker_address = '0x' + log['topics'][2].hex()[-40:]
        
        if decoded['makerAssetId'] == 0:
            # Buy: maker 用 makerAmountFilled USDT 买入，收到 takerAmountFilled shares
            side = 'buy'
            asset_id = decoded['takerAssetId']
            shares = decoded['takerAmountFilled']
            usdt_amount = decoded['makerAmountFilled']
            # 价格 = makerAmountFilled / takerAmountFilled
            price = usdt_amount / shares if shares > 0 else Decimal(0)
        else:
            # Sell: maker 卖出 makerAmountFilled shares，收到 takerAmountFilled USDT
            side = 'sell'
            asset_id = decoded['makerAssetId']
            shares = decoded['makerAmountFilled']
            usdt_amount = decoded['takerAmountFilled']
            # 价格 = takerAmountFilled / makerAmountFilled
            price = usdt_amount / shares if shares > 0 else Decimal(0)
        
        return OrderInfo(
            tx_hash=log['transactionHash'].hex(),
            block_number=log['blockNumber'],
            role='maker',
            side=side,
            address=maker_address,
            asset_id=asset_id,
            shares=shares,
            usdt_amount=usdt_amount,
            fee=decoded['fee'],
            price=price
        )

    def _is_taker_log(self, log: dict) -> bool:
        """
        判断是否为 taker (主动成交) 的 log
        
        主动成交的 Topics 3 为监听地址
        """
        if len(log['topics']) < 4:
            return False
        topic3_address = '0x' + log['topics'][3].hex()[-40:]
        return topic3_address.lower() == MONITORED_ADDRESS.lower()

    def _output_order_info(self, order: OrderInfo, token_type: str = None):
        """输出订单信息"""
        role_cn = "主动成交(Taker)" if order.role == 'taker' else "被动成交(Maker)"
        side_cn = "买入" if order.side == 'buy' else "卖出"
        token_str = f" [{token_type.upper()}]" if token_type else ""
        
        logger.info(f"  【{role_cn}】 {side_cn}{token_str}")
        logger.info(f"    👬地址: {order.address}")
        logger.info(f"    Asset ID: {order.asset_id}")
        logger.info(f"    Shares: {order.shares:.6f}")
        logger.info(f"    💰USDT: {order.usdt_amount:.6f}")
        logger.info(f"    手续费: {order.fee:.6f}")
        logger.info(f"    📈成交价格: {order.price:.6f}")

    def _query_market_by_asset_id(self, asset_id: int) -> Optional[Tuple[str, str, str]]:
        """
        通过 Asset ID 查询 opinion_data 表
        
        Returns:
            (market_title, outcome, token_type) 或 None
            token_type: 'yes' 或 'no'
        """
        try:
            asset_id_str = str(asset_id)
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            
            # 查询 yes_token_id 或 no_token_id 匹配的记录
            cur.execute("""
                SELECT market_title, outcome, yes_token_id, no_token_id 
                FROM opinion_data 
                WHERE yes_token_id = ? OR no_token_id = ?
                LIMIT 1
            """, (asset_id_str, asset_id_str))
            
            row = cur.fetchone()
            conn.close()
            
            if row:
                market_title, outcome, yes_token_id, no_token_id = row
                if yes_token_id == asset_id_str:
                    token_type = 'yes'
                elif no_token_id == asset_id_str:
                    token_type = 'no'
                else:
                    token_type = None
                return (market_title, outcome, token_type)
            return None
        except Exception as e:
            logger.debug(f"查询数据库失败: {e}")
            return None

    def _output_trade_pair(self, tx_hash: str, block_number: int, taker: OrderInfo, maker: OrderInfo):
        """输出配对的交易信息"""
        # 使用 taker 的 Asset ID 查询市场信息
        market_info = None
        taker_token_type = None
        maker_token_type = None
        
        if taker:
            market_info = self._query_market_by_asset_id(taker.asset_id)
            if market_info:
                taker_token_type = market_info[2]
        
        # 也查询 maker 的 token 类型
        if maker:
            maker_info = self._query_market_by_asset_id(maker.asset_id)
            if maker_info:
                maker_token_type = maker_info[2]
        
        logger.info("=" * 70)
        logger.info(f"交易哈希: 0x{tx_hash}")
        # logger.info(f"区块高度: {block_number}")
        
        # 输出市场信息
        if market_info:
            market_title, outcome, _ = market_info
            count = track(market_title, outcome)
            if count >= 15 and self.alert:
                clear_count(market_title, outcome)
                send_emergency_alert()
            logger.info(f"📑Market: {market_title}")
            logger.info(f"📑Outcome: {outcome} ({count})")
        
        logger.info("-" * 70)
        if taker:
            self._output_order_info(taker, taker_token_type)
        if maker:
            self._output_order_info(maker, maker_token_type)
        # logger.info("=" * 70)

    async def _process_transaction(self, tx_hash: str):
        """处理单笔交易"""
        async with self._lock:
            if tx_hash in self.processed_txs:
                logger.debug(f"跳过已处理的交易: 0x{tx_hash[:16]}...")
                return
            self.processed_txs.add(tx_hash)
            logger.debug(f"处理新交易: 0x{tx_hash[:16]}... (已处理总数: {len(self.processed_txs)})")
        
        try:
            receipt = self.w3.eth.get_transaction_receipt(tx_hash)
            block_number = receipt['blockNumber']
            
            # 收集所有 OrderFilled 事件
            taker_events = []  # (log, decoded, taker_address)
            maker_events = []  # (log, decoded, maker_address, counterparty_address)
            
            for log in receipt['logs']:
                if len(log['topics']) < 4:
                    continue
                    
                # 检查是否为 OrderFilled 事件
                topic0 = '0x' + log['topics'][0].hex() if not log['topics'][0].hex().startswith('0x') else log['topics'][0].hex()
                if topic0.lower() != ORDER_FILLED_TOPIC.lower():
                    continue
                    
                decoded = self._decode_order_data(log['data'].hex())
                if not decoded:
                    continue
                
                topic2_address = '0x' + log['topics'][2].hex()[-40:]  # 主体地址
                topic3_address = '0x' + log['topics'][3].hex()[-40:]  # 对手方地址
                
                if topic3_address.lower() == MONITORED_ADDRESS.lower():
                    # 这是 taker 事件: Topics[3] = 监听地址
                    taker_events.append((log, decoded, topic2_address))
                else:
                    # 这是 maker 事件: Topics[2] = maker, Topics[3] = taker
                    maker_events.append((log, decoded, topic2_address, topic3_address))
            
            # 配对 taker 和 maker 事件
            # taker 事件的 Topics[2] (taker地址) 应该匹配 maker 事件的 Topics[3]
            output_pairs = []
            
            logger.debug(f"找到 {len(taker_events)} 个 taker 事件, {len(maker_events)} 个 maker 事件")
            
            for taker_log, taker_decoded, taker_address in taker_events:
                taker_order = self._parse_taker_order(taker_log, taker_decoded)
                
                # 查找配对的 maker 事件
                matched_maker = None
                logger.debug(f"尝试为 taker {taker_address[:10]}... 查找 maker")
                
                for maker_log, maker_decoded, maker_address, counterparty_address in maker_events:
                    logger.debug(f"  检查 maker {maker_address[:10]}..., 对手方: {counterparty_address[:10]}...")
                    # maker 事件的 Topics[3] 应该等于 taker 地址
                    if counterparty_address.lower() == taker_address.lower():
                        logger.debug(f"  地址匹配! 找到配对 maker: {maker_address[:10]}...")
                        matched_maker = self._parse_maker_order(maker_log, maker_decoded)
                        break
                
                if not matched_maker:
                    logger.debug(f"未找到配对的 maker 事件")
                
                # 检查黑名单
                if taker_order.asset_id in ASSET_BLACKLIST:
                    logger.debug(f"Taker Asset ID 在黑名单中，跳过")
                    continue
                if matched_maker and matched_maker.asset_id in ASSET_BLACKLIST:
                    logger.debug(f"Maker Asset ID 在黑名单中，跳过")
                    continue
                
                # 检查价格范围 (仅对 taker 的价格)
                if self.enable_price_filter:
                    if not (self.price_min <= taker_order.price <= self.price_max):
                        logger.debug(f"Taker 价格 {taker_order.price:.4f} 不在 {self.price_min:.4f}-{self.price_max:.4f} 区间，跳过")
                        continue
                
                # 检查阈值: 仅对 taker 生效
                if taker_order.usdt_amount >= self.threshold:
                    output_pairs.append((taker_order, matched_maker))
                else:
                    logger.debug(f"Taker 金额 {taker_order.usdt_amount:.2f} USDT 低于阈值 {self.threshold} USDT，跳过")
            
            # 输出所有配对
            for taker_order, maker_order in output_pairs:
                self._output_trade_pair(tx_hash, block_number, taker_order, maker_order)
        
        except Exception as e:
            logger.error(f"处理交易 {tx_hash} 失败: {e}")

    def get_transfer_logs(self, from_block: int, to_block: int) -> list:
        """
        获取指定区块范围内发送到监听地址的 USDT Transfer 事件
        """
        try:
            # 构建过滤器：USDT Transfer 事件，接收方为监听地址
            monitored_padded = '0x' + MONITORED_ADDRESS[2:].lower().zfill(64)
            
            logs = self.w3.eth.get_logs({
                'fromBlock': from_block,
                'toBlock': to_block,
                'address': Web3.to_checksum_address(USDT_ADDRESS),
                'topics': [
                    TRANSFER_TOPIC,
                    None,  # from: 任意
                    monitored_padded  # to: 监听地址
                ]
            })
            return logs
        except Exception as e:
            logger.error(f"获取 Transfer logs 失败: {e}")
            return []

    async def start_monitoring(self, poll_interval: float = 3.0):
        """
        开始监控
        
        Args:
            poll_interval: 轮询间隔（秒）
        """
        logger.info(f"开始监控，轮询间隔: {poll_interval}s")
        logger.info(f"监听地址: {MONITORED_ADDRESS}")
        logger.info(f"USDT 合约: {USDT_ADDRESS}")
        
        last_block = self.w3.eth.block_number
        logger.info(f"从区块 {last_block} 开始监控")
        
        while True:
            try:
                current_block = self.w3.eth.block_number
                
                if current_block > last_block:
                    logger.debug(f"扫描区块 {last_block + 1} 到 {current_block}")
                    
                    # 获取 Transfer 事件
                    transfer_logs = self.get_transfer_logs(last_block + 1, current_block)
                    
                    # 收集需要处理的交易哈希
                    tx_hashes = set()
                    for log in transfer_logs:
                        tx_hashes.add(log['transactionHash'].hex())
                    
                    if tx_hashes:
                        pass  # 静默处理
                    
                    # 处理每笔交易
                    for tx_hash in tx_hashes:
                        await self._process_transaction(tx_hash)
                    
                    last_block = current_block
                
                await asyncio.sleep(poll_interval)
            
            except BlockNotFound:
                logger.warning("区块未找到，等待重试...")
                await asyncio.sleep(poll_interval)
            except Exception as e:
                logger.error(f"监控循环出错: {e}")
                await asyncio.sleep(poll_interval)


def main():
    parser = argparse.ArgumentParser(description='BNB Chain OrderFilled 事件监控器')
    parser.add_argument(
        '--threshold', '-t',
        type=float,
        default=0.0,
        help='USDT 金额阈值，只输出 Taker 成交金额大于此值的交易 (默认: 0)'
    )
    parser.add_argument(
        '--rpc', '-r',
        type=str,
        default=DEFAULT_RPC,
        help=f'RPC 节点地址 (默认: {DEFAULT_RPC})'
    )
    parser.add_argument(
        '--interval', '-i',
        type=float,
        default=3.0,
        help='轮询间隔秒数 (默认: 3.0)'
    )
    parser.add_argument(
        '--price', '-p',
        type=float,
        default=None,
        help='价格过滤: 设置后只输出价格在 (1-p) 到 p 区间的交易。例如 0.8 表示 0.2-0.8 区间 (默认: 不过滤)'
    )
    parser.add_argument(
        '--debug', '-d',
        action='store_true',
        help='启用调试日志'
    )
    parser.add_argument(
        '--alert', '-a',
        action='store_true',
        help='启用告警'
    )
    
    args = parser.parse_args()
    
    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)
    
    monitor = OrderFilledMonitor(
        rpc_url=args.rpc,
        threshold_usdt=args.threshold,
        price_filter=args.price,
        enable_price_filter=args.price is not None,
        alert=args.alert
    )
    
    try:
        asyncio.run(monitor.start_monitoring(poll_interval=args.interval))
    except KeyboardInterrupt:
        logger.info("监控已停止")


if __name__ == '__main__':
    main()
