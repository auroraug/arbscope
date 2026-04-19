import os
import argparse
import datetime
from collections import defaultdict
from arbscope.core.database import get_conn, init_db

def norm_outcome(s: str) -> str:
    return (s or '').strip().lower()

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--threshold', type=float, default=0.02)
    p.add_argument('--output', default=None)
    args = p.parse_args()

    from arbscope.config import LOGS_DIR
    os.makedirs(LOGS_DIR, exist_ok=True)
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    out = args.output or f'{LOGS_DIR}/arbitrage_scan_{ts}.log'

    conn = get_conn()
    init_db(conn)
    evs = conn.execute('SELECT event_key, canonical_name FROM events').fetchall()

    lines = []
    for ek, name in evs:
        rows = conn.execute('SELECT platform, market_title, outcome_title, yes_price, no_price, end_date FROM market_data WHERE event_key=?', (ek,)).fetchall()
        by_outcome = defaultdict(list)
        for r in rows:
            platform, mtitle, outcome, yp, np, ed = r
            yp = float(yp or 0.0)
            np = float(np or 0.0)
            if yp == 0.0 and np == 0.0:
                continue
            try:
                if ed:
                    d = datetime.datetime.strptime(ed, '%Y-%m-%d').date()
                    if d < (datetime.datetime.utcnow().date() - datetime.timedelta(days=1)):
                        continue
            except Exception:
                pass
            by_outcome[norm_outcome(outcome)].append((platform, mtitle, outcome, yp, np))
        for oc, lst in by_outcome.items():
            if len(lst) < 2:
                continue
            ys = [x[3] for x in lst]
            ns = [x[4] for x in lst]
            dy = max(ys) - min(ys)
            dn = max(ns) - min(ns)
            if dy >= args.threshold or dn >= args.threshold:
                lines.append(f'Event: {name} | Outcome: {lst[0][2]} | yes_diff={dy:.4f} | no_diff={dn:.4f}')
                for platform, mtitle, outcome, yp, np in lst:
                    lines.append(f'  - {platform} | yes={yp:.4f} | no={np:.4f} | market_title={mtitle}')

    with open(out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f'Written {len(lines)} lines to {out}')

if __name__ == '__main__':
    main()
