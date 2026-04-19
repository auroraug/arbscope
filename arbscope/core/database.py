import os
import sqlite3
import time
import re

from arbscope.config import DB_PATH

def ensure_dirs():
    from arbscope.config import DATA_DIR, MARKETS_DIR
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    os.makedirs(MARKETS_DIR, exist_ok=True)

def normalize_key(text: str) -> str:
    if not text:
        return ''
    return re.sub(r'[^a-z0-9]', '', text.lower())

DDL_EVENTS = """
CREATE TABLE IF NOT EXISTS events (
  event_key TEXT PRIMARY KEY,
  canonical_name TEXT UNIQUE NOT NULL,
  category TEXT,
  description TEXT,
  end_date TEXT,
  created_at INTEGER,
  updated_at INTEGER
);
"""

DDL_MARKET = """
CREATE TABLE IF NOT EXISTS market_data (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,
  outcome_id_native TEXT,
  slug TEXT,
  market_title TEXT,
  outcome_title TEXT,
  yes_token_id TEXT UNIQUE,
  no_token_id TEXT UNIQUE,
  yes_price REAL,
  no_price REAL,
  probability REAL,
  volume_usd REAL,
  liquidity_usd REAL,
  end_date TEXT,
  last_seen_ts INTEGER,
  event_key TEXT,
  match_method TEXT,
  match_score REAL,
  status TEXT,
  extra TEXT,
  FOREIGN KEY(event_key) REFERENCES events(event_key) ON UPDATE CASCADE ON DELETE SET NULL,
  UNIQUE(platform, outcome_id_native)
);
"""

DDL_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_market_event_key ON market_data(event_key);",
    "CREATE INDEX IF NOT EXISTS idx_market_end_date ON market_data(end_date);",
    "CREATE INDEX IF NOT EXISTS idx_events_end_date ON events(end_date);",
]

# 平台专用表 DDL
DDL_POLYMARKET_DATA = """
CREATE TABLE IF NOT EXISTS polymarket_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_title TEXT,
    market_title TEXT,
    outcome TEXT,
    platform TEXT DEFAULT 'Polymarket',
    volume_usd REAL,
    liquidity_usd REAL,
    yes_price REAL,
    no_price REAL,
    probability REAL,
    end_date TEXT,
    slug TEXT,
    yes_token_id TEXT,
    no_token_id TEXT,
    outcome_id_native TEXT UNIQUE,
    last_seen_ts INTEGER,
    UNIQUE(outcome_id_native)
);
"""

DDL_OPINION_DATA = """
CREATE TABLE IF NOT EXISTS opinion_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_title TEXT,
    market_title TEXT,
    outcome TEXT,
    platform TEXT DEFAULT 'Opinion',
    volume_usd REAL,
    liquidity_usd REAL,
    yes_price REAL,
    no_price REAL,
    probability REAL,
    end_date TEXT,
    slug TEXT,
    yes_token_id TEXT,
    no_token_id TEXT,
    outcome_id_native TEXT UNIQUE,
    last_seen_ts INTEGER,
    UNIQUE(outcome_id_native)
);
"""

DDL_LIMITLESS_DATA = """
CREATE TABLE IF NOT EXISTS limitless_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_title TEXT,
    market_title TEXT,
    outcome TEXT,
    platform TEXT DEFAULT 'Limitless',
    volume_usd REAL,
    liquidity_usd REAL,
    yes_price REAL,
    no_price REAL,
    probability REAL,
    end_date TEXT,
    slug TEXT,
    yes_token_id TEXT,
    no_token_id TEXT,
    outcome_id_native TEXT UNIQUE,
    last_seen_ts INTEGER,
    UNIQUE(outcome_id_native)
);
"""

DDL_PLATFORM_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_polymarket_end_date ON polymarket_data(end_date);",
    "CREATE INDEX IF NOT EXISTS idx_polymarket_outcome_id ON polymarket_data(outcome_id_native);",
    "CREATE INDEX IF NOT EXISTS idx_opinion_end_date ON opinion_data(end_date);",
    "CREATE INDEX IF NOT EXISTS idx_opinion_outcome_id ON opinion_data(outcome_id_native);",
    "CREATE INDEX IF NOT EXISTS idx_limitless_end_date ON limitless_data(end_date);",
    "CREATE INDEX IF NOT EXISTS idx_limitless_outcome_id ON limitless_data(outcome_id_native);",
]

DDL_EVENT_TITLE_MAP = """
CREATE TABLE IF NOT EXISTS event_title_map (
  source_event_title TEXT PRIMARY KEY,
  source_norm_key TEXT,
  target_event_key TEXT NOT NULL,
  method TEXT,
  created_at INTEGER,
  updated_at INTEGER,
  FOREIGN KEY(target_event_key) REFERENCES events(event_key) ON UPDATE CASCADE ON DELETE CASCADE
);
"""
DDL_EVENT_TITLE_MAP_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_event_title_map_target ON event_title_map(target_event_key);"
]

def get_conn():
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.execute('PRAGMA foreign_keys=ON;')
    conn.execute('PRAGMA journal_mode=WAL;')
    conn.execute('PRAGMA synchronous=NORMAL;')
    conn.execute("PRAGMA auto_vacuum=FULL;")
    return conn

def init_db(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.executescript(DDL_EVENTS)
    # cur.execute("DROP TABLE IF EXISTS market_data;")
    cur.executescript(DDL_MARKET)
    cur.executescript(DDL_EVENT_TITLE_MAP)
    # 创建平台专用表
    cur.executescript(DDL_POLYMARKET_DATA)
    cur.executescript(DDL_OPINION_DATA)
    cur.executescript(DDL_LIMITLESS_DATA)
    for ddl in DDL_INDEXES:
        cur.execute(ddl)
    for ddl in DDL_EVENT_TITLE_MAP_INDEXES:
        cur.execute(ddl)
    for ddl in DDL_PLATFORM_INDEXES:
        cur.execute(ddl)
    conn.commit()

def upsert_event(conn: sqlite3.Connection, canonical_name: str, category: str = None, end_date: str = None):
    now = int(time.time())
    event_key = normalize_key(canonical_name)
    conn.execute(
        """
        INSERT INTO events(event_key, canonical_name, category, end_date, created_at, updated_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(event_key) DO UPDATE SET
            canonical_name=excluded.canonical_name,
            category=COALESCE(excluded.category, events.category),
            end_date=COALESCE(excluded.end_date, events.end_date),
            updated_at=excluded.updated_at
        """,
        (event_key, canonical_name, category, end_date, now, now)
    )
    return event_key

def load_event_keys(conn: sqlite3.Connection):
    cur = conn.execute("SELECT event_key FROM events")
    return {row[0] for row in cur.fetchall()}

def load_event_index(conn: sqlite3.Connection):
    cur = conn.execute("SELECT event_key, canonical_name FROM events")
    keys = set()
    name_map = {}
    for ek, name in cur.fetchall():
        keys.add(ek)
        name_map[normalize_key(name or '')] = ek
    return keys, name_map

def rename_event(conn: sqlite3.Connection, old_canonical: str, new_canonical: str):
    now = int(time.time())
    old_key = normalize_key(old_canonical or '')
    new_key = normalize_key(new_canonical or '')
    if not old_key:
        return upsert_event(conn, new_canonical)
    # if same key, just update name
    if old_key == new_key:
        conn.execute('UPDATE events SET canonical_name=?, updated_at=? WHERE event_key=?', (new_canonical, now, old_key))
        return new_key
    # check existence
    cur = conn.execute('SELECT 1 FROM events WHERE event_key=?', (old_key,))
    if not cur.fetchone():
        return upsert_event(conn, new_canonical)
    cur2 = conn.execute('SELECT 1 FROM events WHERE event_key=?', (new_key,))
    exists_new = cur2.fetchone() is not None
    if exists_new:
        # reassign markets to new_key, drop old, update name on existing new
        conn.execute('UPDATE market_data SET event_key=? WHERE event_key=?', (new_key, old_key))
        conn.execute('DELETE FROM events WHERE event_key=?', (old_key,))
        conn.execute('UPDATE events SET canonical_name=?, updated_at=? WHERE event_key=?', (new_canonical, now, new_key))
    else:
        # update PK; ON UPDATE CASCADE will handle market_data
        conn.execute('UPDATE events SET event_key=?, canonical_name=?, updated_at=? WHERE event_key=?', (new_key, new_canonical, now, old_key))
    return new_key

def load_canonical_index(conn: sqlite3.Connection):
    cur = conn.execute('SELECT canonical_name, event_key FROM events')
    name_to_key = {}
    names = set()
    for name, key in cur.fetchall():
        if name:
            names.add(name)
            name_to_key[name] = key
    return names, name_to_key

def load_title_map(conn: sqlite3.Connection):
    cur = conn.execute('SELECT source_event_title, target_event_key FROM event_title_map')
    m = {}
    norm_m = {}
    for s, k in cur.fetchall():
        if s:
            m[s] = k
            norm_m[normalize_key(s)] = k
    return m, norm_m

def upsert_title_map(conn: sqlite3.Connection, source_title: str, target_event_key: str, method: str = 'auto'):
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO event_title_map(source_event_title, source_norm_key, target_event_key, method, created_at, updated_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(source_event_title) DO UPDATE SET
            target_event_key=excluded.target_event_key,
            method=excluded.method,
            updated_at=excluded.updated_at
        """,
        (source_title, normalize_key(source_title), target_event_key, method, now, now)
    )

def upsert_market(conn: sqlite3.Connection, rec: dict, event_key: str = None, match_method: str = None, match_score: float = None):
    now = int(time.time())
    # map cleaned record to columns
    platform = rec.get('platform')
    outcome_id_native = str(rec.get('outcome_id_native', '')) if rec.get('outcome_id_native') is not None else None
    slug = rec.get('slug')
    market_title = rec.get('market_title')
    outcome_title = rec.get('outcome') or rec.get('outcome_title')
    yes_token_id = rec.get('yesTokenId')
    no_token_id = rec.get('noTokenId')
    yes_price = float(rec.get('yes_price') or 0.0)
    no_price = float(rec.get('no_price') or 0.0)
    probability = float(rec.get('probability') or (yes_price * 100.0))
    volume_usd = float(rec.get('volume_usd') or 0.0)
    liquidity_usd = float(rec.get('liquidity_usd') or 0.0)
    end_date = rec.get('end_date')
    status = rec.get('status')
    extra = None

    conn.execute(
        """
        INSERT INTO market_data(
            platform, outcome_id_native, slug,
            market_title, outcome_title, yes_token_id, no_token_id,
            yes_price, no_price, probability, volume_usd, liquidity_usd,
            end_date, last_seen_ts, event_key, match_method, match_score, status, extra
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(platform, outcome_id_native) DO UPDATE SET
            yes_price=excluded.yes_price,
            no_price=excluded.no_price,
            probability=excluded.probability,
            volume_usd=excluded.volume_usd,
            liquidity_usd=excluded.liquidity_usd,
            end_date=COALESCE(excluded.end_date, market_data.end_date),
            last_seen_ts=excluded.last_seen_ts,
            event_key=COALESCE(excluded.event_key, market_data.event_key),
            match_method=COALESCE(excluded.match_method, market_data.match_method),
            match_score=COALESCE(excluded.match_score, market_data.match_score),
            status=COALESCE(excluded.status, market_data.status)
        """,
        (
            platform, outcome_id_native, slug,
            market_title, outcome_title, yes_token_id, no_token_id,
            yes_price, no_price, probability, volume_usd, liquidity_usd,
            end_date, now, event_key, match_method, match_score, status, extra
        )
    )

def upsert_platform_data(conn: sqlite3.Connection, platform: str, records: list):
    """
    批量导入数据到平台专用表
    platform: 'polymarket', 'opinion', 'limitless'
    records: cleaned 数据列表
    """
    now = int(time.time())
    
    table_map = {
        'polymarket': 'polymarket_data',
        'Polymarket': 'polymarket_data',
        'opinion': 'opinion_data',
        'Opinion': 'opinion_data',
        'limitless': 'limitless_data',
        'Limitless': 'limitless_data',
    }
    
    table_name = table_map.get(platform)
    if not table_name:
        raise ValueError(f"不支持的平台: {platform}")
    
    inserted = 0
    updated = 0
    
    for rec in records:
        outcome_id_native = str(rec.get('outcome_id_native', '')) if rec.get('outcome_id_native') else None
        if not outcome_id_native:
            continue
            
        event_title = rec.get('event_title')
        market_title = rec.get('market_title')
        outcome = rec.get('outcome')
        volume_usd = float(rec.get('volume_usd') or 0.0)
        liquidity_usd = float(rec.get('liquidity_usd') or 0.0)
        yes_price = float(rec.get('yes_price') or 0.0)
        no_price = float(rec.get('no_price') or 0.0)
        probability = float(rec.get('probability') or (yes_price * 100.0))
        end_date = rec.get('end_date')
        slug = rec.get('slug')
        yes_token_id = rec.get('yesTokenId')
        no_token_id = rec.get('noTokenId')
        
        # 检查是否已存在
        cur = conn.execute(f"SELECT 1 FROM {table_name} WHERE outcome_id_native=?", (outcome_id_native,))
        exists = cur.fetchone() is not None
        
        if exists:
            conn.execute(f"""
                UPDATE {table_name} SET
                    event_title=?, market_title=?, outcome=?,
                    volume_usd=?, liquidity_usd=?,
                    yes_price=?, no_price=?, probability=?,
                    end_date=COALESCE(?, end_date),
                    slug=COALESCE(?, slug),
                    yes_token_id=COALESCE(?, yes_token_id),
                    no_token_id=COALESCE(?, no_token_id),
                    last_seen_ts=?
                WHERE outcome_id_native=?
            """, (
                event_title, market_title, outcome,
                volume_usd, liquidity_usd,
                yes_price, no_price, probability,
                end_date, slug, yes_token_id, no_token_id,
                now, outcome_id_native
            ))
            updated += 1
        else:
            conn.execute(f"""
                INSERT INTO {table_name}(
                    event_title, market_title, outcome, platform,
                    volume_usd, liquidity_usd,
                    yes_price, no_price, probability,
                    end_date, slug, yes_token_id, no_token_id,
                    outcome_id_native, last_seen_ts
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                event_title, market_title, outcome, platform.capitalize(),
                volume_usd, liquidity_usd,
                yes_price, no_price, probability,
                end_date, slug, yes_token_id, no_token_id,
                outcome_id_native, now
            ))
            inserted += 1
    
    conn.commit()
    return inserted, updated

def bulk_upsert_platform_data(conn: sqlite3.Connection, platform: str, records: list):
    """
    高性能批量导入数据到平台专用表 (使用 INSERT OR REPLACE)
    platform: 'polymarket', 'opinion', 'limitless'
    records: cleaned 数据列表
    """
    now = int(time.time())
    
    table_map = {
        'polymarket': 'polymarket_data',
        'Polymarket': 'polymarket_data',
        'opinion': 'opinion_data',
        'Opinion': 'opinion_data',
        'limitless': 'limitless_data',
        'Limitless': 'limitless_data',
    }
    
    table_name = table_map.get(platform)
    if not table_name:
        raise ValueError(f"不支持的平台: {platform}")
    
    data_to_insert = []
    for rec in records:
        outcome_id_native = str(rec.get('outcome_id_native', '')) if rec.get('outcome_id_native') else None
        if not outcome_id_native:
            continue
        
        data_to_insert.append((
            rec.get('event_title'),
            rec.get('market_title'),
            rec.get('outcome'),
            platform.capitalize(),
            float(rec.get('volume_usd') or 0.0),
            float(rec.get('liquidity_usd') or 0.0),
            float(rec.get('yes_price') or 0.0),
            float(rec.get('no_price') or 0.0),
            float(rec.get('probability') or 0.0),
            rec.get('end_date'),
            rec.get('slug'),
            rec.get('yesTokenId'),
            rec.get('noTokenId'),
            outcome_id_native,
            now
        ))
    
    if data_to_insert:
        conn.executemany(f"""
            INSERT OR REPLACE INTO {table_name}(
                event_title, market_title, outcome, platform,
                volume_usd, liquidity_usd,
                yes_price, no_price, probability,
                end_date, slug, yes_token_id, no_token_id,
                outcome_id_native, last_seen_ts
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, data_to_insert)
        conn.commit()
    
    return len(data_to_insert)
