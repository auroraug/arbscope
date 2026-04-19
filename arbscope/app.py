import streamlit as st
import pandas as pd
import json
import subprocess
import sys
import os
import time
from datetime import datetime, timedelta
from typing import List, Dict
from arbscope.core.database import get_conn, init_db, load_event_keys, upsert_market, normalize_key
from arbscope.core.importer import import_cleaned, PENDING_PATH
from arbscope.core.cleaner import delete_expired_markets

# Import the scheduler starter
from arbscope.scheduler import start_scheduler

st.set_page_config(page_title='ArbScope - 预测市场套利系统', layout='wide')

# Start the background scheduler
@st.cache_resource
def init_background_scheduler():
    start_scheduler()
    return True

init_background_scheduler()

st.sidebar.title('导航')
page = st.sidebar.radio('选择页面', ['市场对比', '事件映射管理', '数据刷新与定时更新', '套利详情'])

def query_df(sql: str, params: tuple = ()): 
    conn = get_conn()
    init_db(conn)
    df = pd.read_sql_query(sql, conn, params=params)
    return df

def load_pending() -> List[Dict]:
    try:
        with open(PENDING_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return []

if page == '市场对比':
    st.title('Markets')
    df = query_df(
        "SELECT COALESCE(e.canonical_name, '') AS event, m.platform, m.market_title AS title, m.outcome_title AS outcome, m.probability, m.volume_usd, m.yes_price, m.no_price, m.end_date FROM market_data m LEFT JOIN events e ON e.event_key=m.event_key ORDER BY m.last_seen_ts DESC"
    )
    search = st.text_input('Retrieve event/result')
    if search:
        # 使用regex=False避免用户输入中的括号、问号等被当作正则表达式特殊字符导致匹配失败
        s = search.strip()
        mask_event = df['event'].fillna('').str.contains(s, case=False, regex=False)
        mask_outcome = df['outcome'].fillna('').str.contains(s, case=False, regex=False)
        df = df[mask_event | mask_outcome]
    st.dataframe(df, use_container_width=True)

    st.subheader('套利扫描 (Arbitrage Scanner)')
    # Default threshold 2 means 2% profit margin required (i.e., total cost <= 0.98)
    thr_pct = st.number_input('套利阈值 (%, 默认2)', min_value=0.0, value=2.0, step=0.5)
    fdf = df.copy()
    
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
                if d < (datetime.utcnow().date() - timedelta(days=1)):
                    return False
            except Exception:
                pass
        return True

    fdf = fdf[fdf.apply(valid_row, axis=1)]
    
    if not fdf.empty:
        # Group by (Event, Outcome)
        grp = {}
        for _, r in fdf.iterrows():
            key = (r['event'], norm_o(r['outcome']))
            # Store (platform, yes_price, no_price)
            grp.setdefault(key, []).append((
                r['platform'], 
                float(r['yes_price'] or 0.0), 
                float(r['no_price'] or 0.0)
            ))
        
        rows = []
        # Max allowed cost for arbitrage (e.g. 1.0 - 0.02 = 0.98)
        max_cost = 1.0 - (thr_pct / 100.0)
        
        for (ev, oc), lst in grp.items():
            if len(lst) < 1:
                continue
            
            # Find min Yes and min No across all platforms for this outcome
            # lst items: (platform, yes, no)
            
            # Sort by yes price ascending to find best Yes (buy low)
            sorted_yes = sorted(lst, key=lambda x: x[1])
            best_yes_item = sorted_yes[0] # (plat, yes, no)
            min_yes_price = best_yes_item[1]
            best_yes_plat = best_yes_item[0]
            
            # Sort by no price ascending to find best No (buy low)
            sorted_no = sorted(lst, key=lambda x: x[2])
            best_no_item = sorted_no[0]
            min_no_price = best_no_item[2]
            best_no_plat = best_no_item[0]
            
            # Check arbitrage condition
            cost_sum = min_yes_price + min_no_price
            
            if cost_sum > 0 and cost_sum <= max_cost:
                # Format: Event | Outcome | Best Yes (Plat: Price) | Best No (Plat: Price) | Sum
                rows.append({
                    'event': ev,
                    'outcome': oc,
                    'best_yes': f"{best_yes_plat} ({min_yes_price:.3f})",
                    'best_no': f"{best_no_plat} ({min_no_price:.3f})",
                    'sum': round(cost_sum, 4),
                    'profit_pct': f"{(1.0 - cost_sum)*100:.2f}%"
                })
                
        res = pd.DataFrame(rows)
        if not res.empty:
            st.write(f"发现 {len(res)} 个套利机会 (Cost <= {max_cost:.2f})")
            st.dataframe(
                res.sort_values(['sum'], ascending=True), 
                use_container_width=True,
                column_config={
                    "event": "Event",
                    "outcome": "Outcome",
                    "best_yes": "Min Yes (Buy)",
                    "best_no": "Min No (Buy)",
                    "sum": "Total Cost",
                    "profit_pct": "Profit %"
                }
            )
        else:
            st.info("未发现满足条件的套利机会")

        st.divider()
        st.subheader('跨平台价差扫描 (Price Diff Scanner)')
        diff_thr = st.number_input('价差阈值 (Price Diff)', min_value=0.0, value=0.05, step=0.01)
        
        diff_rows = []
        for (ev, oc), lst in grp.items():
            if len(lst) < 2:
                continue
            ys = [x[1] for x in lst]
            ns = [x[2] for x in lst]
            dy = max(ys) - min(ys)
            dn = max(ns) - min(ns)
            
            if dy >= diff_thr or dn >= diff_thr:
                diff_rows.append({
                    'event': ev,
                    'outcome': oc,
                    'yes_diff': round(dy, 4),
                    'no_diff': round(dn, 4),
                    'count': len(lst)
                })
                
        diff_res = pd.DataFrame(diff_rows)
        if not diff_res.empty:
            st.write(f"发现 {len(diff_res)} 个价差机会 (Diff >= {diff_thr})")
            st.dataframe(
                diff_res.sort_values(['yes_diff', 'no_diff'], ascending=False),
                use_container_width=True,
                column_config={
                    "event": "Event",
                    "outcome": "Outcome",
                    "yes_diff": "Max Yes Diff",
                    "no_diff": "Max No Diff",
                    "count": "Platforms"
                }
            )
        else:
            st.info("未发现满足条件的价差")

elif page == '事件映射管理':
    st.title('事件映射管理')
    conn = get_conn()
    init_db(conn)
    # 左栏：事件列表管理
    col_left, col_right = st.columns([1,2])
    with col_left:
        st.subheader('事件列表')
        events_df = pd.read_sql_query('SELECT event_key, canonical_name FROM events ORDER BY canonical_name ASC', conn)
        st.dataframe(events_df, use_container_width=True, height=300)
        new_name = st.text_input('新增/重命名事件名')
        target_event_name = st.selectbox('选择要重命名的事件（可留空表示新增）', [''] + events_df['canonical_name'].tolist())
        if st.button('提交事件变更'):
            if new_name.strip():
                from arbscope.core.database import upsert_event, rename_event
                if target_event_name:
                    rename_event(conn, target_event_name.strip(), new_name.strip())
                else:
                    upsert_event(conn, new_name.strip())
                conn.commit()
                st.success('事件变更已提交')
                st.rerun()
        del_names = st.multiselect('选择要删除的事件（删除后将移除相关市场并删除映射）', events_df['canonical_name'].tolist())
        if st.button('删除选定事件') and del_names:
            from arbscope.core.database import normalize_key
            for del_name in del_names:
                del_key = normalize_key(del_name)
                conn.execute('DELETE FROM market_data WHERE event_key=?', (del_key,))
                conn.execute('DELETE FROM event_title_map WHERE target_event_key=?', (del_key,))
                conn.execute('DELETE FROM events WHERE event_key=?', (del_key,))
            conn.commit()
            st.success(f'已删除 {len(del_names)} 个事件及其相关市场、映射')

    with col_right:
        st.subheader('已映射市场（批量修改映射表）')
        mapped_df = pd.read_sql_query("SELECT m.platform, m.market_title AS title, m.outcome_title AS outcome, e.canonical_name AS event FROM market_data m LEFT JOIN events e ON e.event_key=m.event_key WHERE m.event_key IS NOT NULL ORDER BY m.last_seen_ts DESC", conn)
        st.dataframe(mapped_df[['event','platform','title','outcome']], use_container_width=True, height=260)
        # 源事件名来自映射表
        title_map_df = pd.read_sql_query('SELECT source_event_title FROM event_title_map ORDER BY source_event_title ASC', conn)
        source_choices = title_map_df['source_event_title'].tolist()
        selected_sources = st.multiselect('选择源事件名（来自映射表）', source_choices)
        dest_event = st.selectbox('映射至事件', events_df['canonical_name'].tolist())
        if st.button('批量修改映射') and selected_sources and dest_event:
            from arbscope.core.database import upsert_title_map
            new_key = normalize_key(dest_event)
            for s in selected_sources:
                upsert_title_map(conn, s, new_key, method='manual')
            conn.commit()
            st.success('映射表已批量更新')
        if st.button('刷新（执行导入脚本）'):
            try:
                subprocess.run([sys.executable, '-m', 'arbscope.core.importer'], check=True)
                st.success('已刷新并导入最新数据')
            except Exception as e:
                st.error(f'刷新失败：{e}')

        st.subheader('新市场映射（待处理）')
        pending = load_pending()
        if pending:
            pend_df = pd.DataFrame([{
                'index': i,
                'platform': r.get('platform'),
                'title': r.get('event_title') or r.get('market_title'),
                'outcome': r.get('outcome') or r.get('outcome_title'),
            } for i, r in enumerate(pending)])
            kw = st.text_input('筛选关键词（按标题或结果）')
            view_df = pend_df
            if kw:
                s = kw.lower()
                view_df = view_df[view_df['title'].str.lower().str.contains(s) | view_df['outcome'].str.lower().str.contains(s)]
            st.dataframe(view_df[['index','platform','title','outcome']], use_container_width=True, height=240)

            dest_event = st.selectbox('映射到事件', events_df['canonical_name'].tolist())

            # 明确选择源事件名进行批量映射
            source_titles = sorted(view_df['title'].dropna().unique().tolist())
            selected_titles = st.multiselect('选择源事件名（将这些源事件名的全部新数据映射到目标事件名）', source_titles)
            if st.button('批量入库并映射所选源事件名') and selected_titles:
                new_key = normalize_key(dest_event)
                # 找出pending中所有源事件名在selected_titles的索引
                targets = []
                for i, rec in enumerate(pending):
                    t = rec.get('event_title') or rec.get('market_title') or ''
                    if t in selected_titles:
                        targets.append(i)
                for i in sorted(targets, reverse=True):
                    rec = pending[i]
                    upsert_market(conn, rec, event_key=new_key, match_method='manual', match_score=1.0)
                    src_title = rec.get('event_title') or rec.get('market_title') or ''
                    if src_title:
                        from arbscope.core.database import upsert_title_map
                        upsert_title_map(conn, src_title, new_key, method='manual')
                    pending.pop(i)
                conn.commit()
                with open(PENDING_PATH, 'w', encoding='utf-8') as f:
                    json.dump(pending, f, indent=2, ensure_ascii=False)
                st.success(f'已批量入库并映射 {len(targets)} 条')
                pending = load_pending()
        else:
            st.info('暂无新市场待处理')

elif page == '数据刷新与定时更新':
    st.title('数据刷新与定时更新')
    st.write('自动任务已在后台运行：每1分钟刷新Outcomes，每8小时刷新全量市场。')

    st.subheader('过期数据清理')
    if st.button('手动删除过期/无效市场数据'):
        try:
            cnt = delete_expired_markets()
            st.success(f'清理完成，共删除 {cnt} 条过期或无效数据')
        except Exception as e:
            st.error(f'清理失败：{e}')
            
    st.subheader('数据抓取与刷新')
    opinion_key = st.text_input('Opinion API Key（可选）')
    
    col1, col2 = st.columns(2)
    with col1:
        if st.button('手动刷新 Outcomes (refresh_outcomes)'):
            # 1. refresh_outcomes.py
            # 2. db.import_cleaned_to_db
            try:
                st.info('正在运行 refresh_outcomes.py ...')
                subprocess.run([sys.executable, '-m', 'arbscope.collectors.refresher'], check=True)
                st.info('正在导入数据库 ...')
                inserted, pending_cnt = import_cleaned()
                st.success(f'Outcomes 刷新完成，入库 {inserted} 条，待处理 {pending_cnt} 条')
            except Exception as e:
                st.error(f'刷新失败：{e}')

elif page == '套利详情':
    # ==================== 套利详情页面样式 ====================
    st.markdown("""
    <style>
    /* 页面标题样式 */
    .arb-page-title {
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        color: white;
        padding: 20px 30px;
        border-radius: 16px;
        margin-bottom: 24px;
        box-shadow: 0 8px 32px rgba(102, 126, 234, 0.3);
    }
    .arb-page-title h1 {
        margin: 0;
        font-size: 28px;
        font-weight: 700;
        letter-spacing: 1px;
    }
    .arb-page-title p {
        margin: 8px 0 0 0;
        opacity: 0.9;
        font-size: 14px;
    }
    
    /* 控制面板卡片 */
    .control-card {
        background: linear-gradient(145deg, #f8f9fe 0%, #ffffff 100%);
        border: 1px solid #e8ecf4;
        border-radius: 12px;
        padding: 20px;
        box-shadow: 0 4px 16px rgba(0,0,0,0.04);
        margin-bottom: 16px;
    }
    
    /* 结果区域标题 */
    .section-header {
        background: linear-gradient(90deg, #f093fb 0%, #f5576c 100%);
        color: white;
        padding: 12px 20px;
        border-radius: 10px;
        font-weight: 600;
        font-size: 16px;
        margin: 16px 0 12px 0;
        display: flex;
        align-items: center;
        gap: 8px;
    }
    .section-header-auto {
        background: linear-gradient(90deg, #4facfe 0%, #00f2fe 100%);
    }
    .section-header-manual {
        background: linear-gradient(90deg, #43e97b 0%, #38f9d7 100%);
    }
    .section-header-ob {
        background: linear-gradient(90deg, #fa709a 0%, #fee140 100%);
    }
    
    /* 订单薄容器 */
    .orderbook-container {
        display: flex;
        gap: 16px;
        margin: 16px 0;
    }
    .orderbook-panel {
        flex: 1;
        background: linear-gradient(180deg, #1a1f36 0%, #252b48 100%);
        border-radius: 12px;
        padding: 16px;
        color: #e0e6ed;
        font-family: 'Monaco', 'Menlo', monospace;
        font-size: 12px;
        box-shadow: 0 8px 24px rgba(0,0,0,0.15);
    }
    .ob-title {
        color: #fff;
        font-weight: 700;
        font-size: 14px;
        margin-bottom: 8px;
        padding-bottom: 8px;
        border-bottom: 2px solid #3d4566;
        display: flex;
        align-items: center;
        gap: 8px;
    }
    .ob-platform-badge {
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        padding: 3px 10px;
        border-radius: 20px;
        font-size: 11px;
        font-weight: 600;
    }
    .ob-outcome-badge {
        background: linear-gradient(135deg, #f093fb 0%, #f5576c 100%);
        color: white;
        padding: 2px 8px;
        border-radius: 12px;
        font-size: 10px;
        font-weight: 600;
        margin-left: auto;
    }
    .ob-market-title {
        color: #a0aec0;
        font-size: 11px;
        margin-bottom: 12px;
        word-break: break-word;
        line-height: 1.4;
    }
    /* YES/NO 双列布局 */
    .ob-dual-container {
        display: flex;
        gap: 12px;
    }
    .ob-side {
        flex: 1;
        background: rgba(0,0,0,0.2);
        border-radius: 8px;
        padding: 10px;
    }
    .ob-side-yes {
        border-left: 3px solid #68d391;
    }
    .ob-side-no {
        border-left: 3px solid #fc8181;
    }
    .ob-side-title {
        font-weight: 700;
        font-size: 12px;
        margin-bottom: 8px;
        display: flex;
        align-items: center;
        gap: 6px;
    }
    .ob-side-title-yes { color: #68d391; }
    .ob-side-title-no { color: #fc8181; }
    .ob-section-label {
        color: #667eea;
        font-weight: 600;
        font-size: 10px;
        text-transform: uppercase;
        letter-spacing: 0.5px;
        margin: 8px 0 4px 0;
    }
    .ob-row {
        display: flex;
        justify-content: space-between;
        padding: 2px 0;
        font-size: 10px;
    }
    .ob-price-ask { color: #fc8181; }
    .ob-price-bid { color: #68d391; }
    .ob-size { color: #a0aec0; }
    
    /* 日志区域 */
    .log-section {
        background: #1e2132;
        border-radius: 10px;
        padding: 16px;
        margin-top: 16px;
    }
    .log-header {
        color: #a0aec0;
        font-size: 13px;
        font-weight: 600;
        margin-bottom: 10px;
        display: flex;
        align-items: center;
        gap: 6px;
    }
    .log-content {
        background: #0d1117;
        border-radius: 6px;
        padding: 12px;
        font-family: 'Monaco', 'Menlo', monospace;
        font-size: 11px;
        color: #7ee787;
        max-height: 180px;
        overflow-y: auto;
        line-height: 1.6;
    }
    
    /* 状态徽章 */
    .status-badge {
        display: inline-block;
        padding: 4px 12px;
        border-radius: 20px;
        font-size: 12px;
        font-weight: 600;
    }
    .status-success {
        background: linear-gradient(135deg, #43e97b 0%, #38f9d7 100%);
        color: #065f46;
    }
    .status-pending {
        background: linear-gradient(135deg, #ffecd2 0%, #fcb69f 100%);
        color: #9a3412;
    }
    
    /* 数据表格美化 */
    .stDataFrame {
        border-radius: 10px;
        overflow: hidden;
    }
    </style>
    """, unsafe_allow_html=True)
    
    # 页面标题
    st.markdown("""
    <div class="arb-page-title">
        <h1>📊 套利详情分析</h1>
        <p>实时订单薄对比与套利机会计算</p>
    </div>
    """, unsafe_allow_html=True)
    
    if 'arb_logs' not in st.session_state:
        st.session_state['arb_logs'] = []
    if 'auto_results' not in st.session_state:
        st.session_state['auto_results'] = []
    if 'manual_results' not in st.session_state:
        st.session_state['manual_results'] = []
    
    # ==================== 控制面板 ====================
    st.markdown('<div class="control-card">', unsafe_allow_html=True)
    col_ctrl1, col_ctrl2, col_ctrl3 = st.columns([2, 2, 1])
    
    with col_ctrl1:
        thr_pct = st.number_input('🎯 套利阈值 (%)', min_value=0.0, value=1.0, step=0.5, 
                                   help='设置最小利润阈值，默认1%')
    with col_ctrl2:
        qty = st.number_input('📦 套利数量 (shares)', min_value=1, step=1, value=100,
                             help='输入计划套利的份额数量')
    with col_ctrl3:
        st.write("")  # 垂直对齐
        st.write("")
        if st.button('🔄 获取订单薄', use_container_width=True, type="primary"):
            try:
                env = os.environ.copy()
                env['THRESHOLD_PCT'] = str(thr_pct)
                subprocess.run([sys.executable, '-m', 'arbscope.arbitrage.scanner'], check=True, env=env)
                st.session_state['arb_logs'].append(f'✅ [{datetime.now().strftime("%H:%M:%S")}] 订单薄获取完成，阈值={thr_pct}%')
                st.success('✅ 订单薄已获取并缓存')
            except Exception as e:
                st.session_state['arb_logs'].append(f'❌ [{datetime.now().strftime("%H:%M:%S")}] 订单薄获取失败：{e}')
                st.error(f'订单薄获取失败：{e}')
    st.markdown('</div>', unsafe_allow_html=True)
    
    # ==================== 计算按钮区 ====================
    calc_col1, calc_col2 = st.columns(2)
    
    with calc_col1:
        st.markdown('<div class="section-header section-header-auto">🤖 自动计算</div>', unsafe_allow_html=True)
        if st.button('运行自动计算', use_container_width=True, key='auto_calc'):
            try:
                out = subprocess.run([sys.executable, '-m', 'arbscope.arbitrage.optimizer'], check=True, capture_output=True, text=True)
                st.session_state['auto_results'] = json.loads(out.stdout or '[]')
                st.session_state['arb_logs'].append(f'✅ [{datetime.now().strftime("%H:%M:%S")}] 自动计算完成，发现 {len(st.session_state["auto_results"])} 个机会')
            except Exception as e:
                st.session_state['arb_logs'].append(f'❌ [{datetime.now().strftime("%H:%M:%S")}] 自动计算失败：{e}')
                st.error(f'自动计算失败：{e}')
    
    with calc_col2:
        st.markdown('<div class="section-header section-header-manual">✋ 手动计算</div>', unsafe_allow_html=True)
        if st.button('运行手动计算', use_container_width=True, key='manual_calc'):
            if qty and qty > 0:
                try:
                    env = os.environ.copy()
                    env['ARBITRAGE_QTY'] = str(qty)
                    env['ARBITRAGE_THRESHOLD_PCT'] = str(thr_pct)
                    out = subprocess.run([sys.executable, '-m', 'arbscope.arbitrage.calculator'], check=True, capture_output=True, text=True, env=env)
                    st.session_state['manual_results'] = json.loads(out.stdout or '[]')
                    st.session_state['arb_logs'].append(f'✅ [{datetime.now().strftime("%H:%M:%S")}] 手动计算完成，发现 {len(st.session_state["manual_results"])} 个机会')
                except Exception as e:
                    st.session_state['arb_logs'].append(f'❌ [{datetime.now().strftime("%H:%M:%S")}] 手动计算失败：{e}')
                    st.error(f'手动计算失败：{e}')
            else:
                st.warning('请输入有效的套利数量')
    
    # ==================== 结果展示区 ====================
    res_col1, res_col2 = st.columns(2)
    
    with res_col1:
        if st.session_state.get('auto_results'):
            st.markdown(f"<span class='status-badge status-success'>找到 {len(st.session_state['auto_results'])} 个机会</span>", unsafe_allow_html=True)
            df_auto = pd.DataFrame(st.session_state['auto_results'])
            # 移除tokenId列，保留市场相关信息
            display_cols = ['event', 'outcome', 'yes_platform', 'no_platform', 'yes_avg', 'no_avg', 'sum', 'qty', 'profit', 'roi']
            display_cols = [c for c in display_cols if c in df_auto.columns]
            st.dataframe(df_auto[display_cols], use_container_width=True, height=200)
        else:
            st.info('📭 暂无自动计算结果，请点击"运行自动计算"')
    
    with res_col2:
        if st.session_state.get('manual_results'):
            st.markdown(f"<span class='status-badge status-success'>找到 {len(st.session_state['manual_results'])} 个机会</span>", unsafe_allow_html=True)
            df_manual = pd.DataFrame(st.session_state['manual_results'])
            display_cols = ['event', 'outcome', 'yes_platform', 'no_platform', 'yes_avg', 'no_avg', 'sum', 'qty', 'profit', 'roi']
            display_cols = [c for c in display_cols if c in df_manual.columns]
            st.dataframe(df_manual[display_cols], use_container_width=True, height=200)
        else:
            st.info('📭 暂无手动计算结果，请点击"运行手动计算"')
    
    # ==================== 订单薄对比区 ====================
    st.markdown('<div class="section-header section-header-ob">📈 订单薄对比</div>', unsafe_allow_html=True)
    
    ob_col1, ob_col2 = st.columns([1, 3])
    
    with ob_col1:
        cmp_source = st.radio('选择来源', ['自动计算', '手动计算'], horizontal=True)
        src_list = st.session_state.get('auto_results', []) if cmp_source == '自动计算' else st.session_state.get('manual_results', [])
    
    if src_list:
        with ob_col2:
            # 生成选择器显示文本
            options = [f"#{i}: {r.get('event', '')[:30]}... | {r.get('outcome', '')}" for i, r in enumerate(src_list)]
            selected_idx = st.selectbox('选择记录', range(len(options)), format_func=lambda x: options[x])
        
        rec = src_list[int(selected_idx)]
        yes_plat = (rec.get('yes_platform') or rec.get('platform') or '').strip()
        no_plat = (rec.get('no_platform') or '').strip()
        ev = (rec.get('event') or '').strip()
        oc = (rec.get('outcome') or '').strip().lower()
        
        conn = get_conn()
        init_db(conn)
        
        def find_market_info(platform_name: str, event_name: str, outcome_norm: str) -> dict:
            """获取市场信息，包括yes_token_id和market_title"""
            try:
                df = pd.read_sql_query(
                    """
                    SELECT m.yes_token_id, m.market_title
                    FROM market_data m
                    LEFT JOIN events e ON e.event_key = m.event_key
                    WHERE LOWER(m.platform)=LOWER(?)
                      AND e.canonical_name=?
                      AND LOWER(TRIM(m.outcome_title))=?
                      AND m.yes_token_id IS NOT NULL
                    LIMIT 1
                    """,
                    conn,
                    params=(platform_name, event_name, outcome_norm)
                )
                if not df.empty:
                    return {
                        'yes_token_id': str(df.iloc[0]['yes_token_id'] or ''),
                        'market_title': str(df.iloc[0]['market_title'] or '')
                    }
                return {'yes_token_id': '', 'market_title': ''}
            except Exception:
                return {'yes_token_id': '', 'market_title': ''}
        
        # 获取两个平台的市场信息
        info1 = find_market_info(yes_plat, ev, oc)
        info2 = find_market_info(no_plat, ev, oc)
        
        tid1 = str(rec.get('yes_token_id') or info1.get('yes_token_id') or '')
        tid2 = info2.get('yes_token_id', '')
        title1 = info1.get('market_title', '')
        title2 = info2.get('market_title', '')
        outcome_display = rec.get('outcome', '')  # 获取outcome用于显示
        conn.close()
        
        if tid1 and tid2:
            try:
                env = os.environ.copy()
                env['OB_TITLE1'] = title1
                env['OB_TITLE2'] = title2
                env['OB_OUTCOME'] = outcome_display  # 传递outcome
                out = subprocess.run(
                    [sys.executable, '-m', 'arbscope.arbitrage.orderbook', tid1, tid2, '--json'], 
                    check=True, capture_output=True, text=True, env=env
                )
                ob_data = json.loads(out.stdout or '{}')
                
                if 'orderbooks' in ob_data and ob_data['orderbooks']:
                    ob_cols = st.columns(len(ob_data['orderbooks']))
                    
                    for i, ob in enumerate(ob_data['orderbooks']):
                        with ob_cols[i]:
                            platform = ob.get('platform', 'Unknown')
                            market_title = ob.get('market_title', 'Unknown')
                            outcome = ob.get('outcome', '')
                            
                            # 构建 YES 订单薄 HTML
                            yes_asks_html = ""
                            for lvl in reversed(ob.get('yes_asks', [])[:6]):
                                price = float(lvl.get('price', 0))
                                size = float(lvl.get('size', 0))
                                yes_asks_html += f'<div class="ob-row"><span class="ob-price-ask">{price:.4f}</span><span class="ob-size">{size:.2f}</span></div>'
                            
                            yes_bids_html = ""
                            for lvl in ob.get('yes_bids', [])[:6]:
                                price = float(lvl.get('price', 0))
                                size = float(lvl.get('size', 0))
                                yes_bids_html += f'<div class="ob-row"><span class="ob-price-bid">{price:.4f}</span><span class="ob-size">{size:.2f}</span></div>'
                            
                            # 构建 NO 订单薄 HTML
                            no_asks_html = ""
                            for lvl in reversed(ob.get('no_asks', [])[:6]):
                                price = float(lvl.get('price', 0))
                                size = float(lvl.get('size', 0))
                                no_asks_html += f'<div class="ob-row"><span class="ob-price-ask">{price:.4f}</span><span class="ob-size">{size:.2f}</span></div>'
                            
                            no_bids_html = ""
                            for lvl in ob.get('no_bids', [])[:6]:
                                price = float(lvl.get('price', 0))
                                size = float(lvl.get('size', 0))
                                no_bids_html += f'<div class="ob-row"><span class="ob-price-bid">{price:.4f}</span><span class="ob-size">{size:.2f}</span></div>'
                            
                            # 截断market_title
                            display_title = market_title[:50] + '...' if len(market_title) > 50 else market_title
                            
                            st.markdown(f"""
                            <div class="orderbook-panel">
                                <div class="ob-title">
                                    <span class="ob-platform-badge">{platform}</span>
                                    {f'<span class="ob-outcome-badge">{outcome}</span>' if outcome else ''}
                                </div>
                                <div class="ob-market-title">{display_title}</div>
                                <div class="ob-dual-container">
                                    <div class="ob-side ob-side-yes">
                                        <div class="ob-side-title ob-side-title-yes">✅ YES</div>
                                        <div class="ob-section-label">📉 Asks</div>
                                        {yes_asks_html if yes_asks_html else '<div class="ob-row"><span class="ob-size">-</span></div>'}
                                        <div style="border-bottom: 1px dashed #4a5568; margin: 4px 0;"></div>
                                        <div class="ob-section-label">📈 Bids</div>
                                        {yes_bids_html if yes_bids_html else '<div class="ob-row"><span class="ob-size">-</span></div>'}
                                    </div>
                                    <div class="ob-side ob-side-no">
                                        <div class="ob-side-title ob-side-title-no">❌ NO</div>
                                        <div class="ob-section-label">📉 Asks</div>
                                        {no_asks_html if no_asks_html else '<div class="ob-row"><span class="ob-size">-</span></div>'}
                                        <div style="border-bottom: 1px dashed #4a5568; margin: 4px 0;"></div>
                                        <div class="ob-section-label">📈 Bids</div>
                                        {no_bids_html if no_bids_html else '<div class="ob-row"><span class="ob-size">-</span></div>'}
                                    </div>
                                </div>
                            </div>
                            """, unsafe_allow_html=True)
                    
                    st.session_state['arb_logs'].append(f'📊 [{datetime.now().strftime("%H:%M:%S")}] 订单薄对比已展示：{yes_plat} vs {no_plat}')
                else:
                    st.warning('⚠️ 未能获取订单薄数据，请确保已获取订单薄')
                    
            except Exception as e:
                st.session_state['arb_logs'].append(f'❌ [{datetime.now().strftime("%H:%M:%S")}] 订单薄对比失败：{e}')
                st.error(f'订单薄对比失败：{e}')
        else:
            st.info('ℹ️ 未找到两个平台的token信息，请先获取订单薄或调整筛选条件')
    else:
        st.info('📭 请先运行自动计算或手动计算以获取套利记录')
    
    # ==================== 操作日志 ====================
    st.markdown("""
    <div class="log-section">
        <div class="log-header">📋 操作日志</div>
        <div class="log-content">
    """, unsafe_allow_html=True)
    
    logs = st.session_state.get('arb_logs', [])
    if logs:
        log_text = '<br>'.join(logs[-20:])  # 只显示最近20条
        st.markdown(f"{log_text}</div></div>", unsafe_allow_html=True)
    else:
        st.markdown("暂无操作记录</div></div>", unsafe_allow_html=True)

