import json
import os
from typing import List, Dict, Any
from arbscope.core.database import get_conn, init_db, normalize_key, load_canonical_index, load_title_map, upsert_market, upsert_title_map

from arbscope.config import PENDING_PATH, MARKETS_DIR
import os as _os

def read_json(path: str) -> List[Dict[str, Any]]:
    if not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8') as f:
        try:
            data = json.load(f)
            if isinstance(data, dict):
                # Limitless raw/Opinion raw are dicts; cleaned are lists
                return data.get('data', data.get('result', {}).get('list', []))
            return data
        except Exception:
            return []

def candidate_keys(rec: Dict[str, Any]):
    order = [rec.get('event_title'), rec.get('market_title'), rec.get('group_key'), rec.get('slug')]
    return [normalize_key(x or '') for x in order if normalize_key(x or '')]

def import_cleaned(enable_rule2: bool = False, enable_rule3: bool = False):
    # paths = ['./markets/test.json']
    paths = [_os.path.join(MARKETS_DIR, f) for f in ['polymarket_cleaned.json', 'opinion_cleaned.json', 'limitless_cleaned.json']]
    all_recs: List[Dict[str, Any]] = []
    for p in paths:
        all_recs.extend(read_json(p) or [])

    conn = get_conn()
    init_db(conn)
    canonical_names, canonical_map = load_canonical_index(conn)
    title_map, norm_title_map = load_title_map(conn)
    canonical_keys = set(canonical_map.values())

    pending: List[Dict[str, Any]] = []
    inserted = 0
    for rec in all_recs:
        matched_key = None
        match_method = None
        src_title = rec.get('event_title') or ''
        if src_title and src_title in canonical_names:
            matched_key = canonical_map[src_title]
            match_method = 'auto_exact'
            upsert_title_map(conn, src_title, matched_key, method=match_method)
        else:
            src_norm = normalize_key(src_title)
            if src_norm and src_norm in canonical_keys:
                matched_key = src_norm
                match_method = 'auto_norm'
                upsert_title_map(conn, src_title, matched_key, method=match_method)
            elif src_title and src_title in title_map:
                matched_key = title_map[src_title]
                match_method = 'title_map'
            elif src_norm and src_norm in norm_title_map:
                matched_key = norm_title_map[src_norm]
                match_method = 'title_map_norm'
        if matched_key:
            upsert_market(conn, rec, event_key=matched_key, match_method=match_method, match_score=1.0)
            inserted += 1
        else:
            pending.append(rec)

    conn.commit()

    # Write pending new markets for UI manual mapping
    try:
        with open(PENDING_PATH, 'w', encoding='utf-8') as f:
            json.dump(pending, f, indent=2, ensure_ascii=False)
    except Exception:
        pass

    return inserted, len(pending)

if __name__ == '__main__':
    inserted, pending_count = import_cleaned()
    print(f'Inserted mapped markets: {inserted}, pending new markets: {pending_count}')
