import argparse
import datetime
from arbscope.core.database import get_conn, init_db

def delete_expired_markets(dry_run: bool = False) -> int:
    conn = get_conn()
    init_db(conn)

    # Criteria 1: yes_price + no_price == 0
    # Criteria 2: end_date < (UTC now - 1 day)
    
    # Calculate cutoff date string (YYYY-MM-DD)
    # Using UTC now.
    cutoff_date = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime('%Y-%m-%d')
    
    # SQL logic:
    # Delete if:
    # 1. (yes_price + no_price) == 0
    # OR
    # 2. end_date is valid (not empty/null) AND end_date < cutoff_date
    
    sql_select = """
    SELECT id FROM market_data 
    WHERE (yes_price + no_price < 0.5) 
       OR (end_date IS NOT NULL AND end_date != '' AND end_date < ?)
    """
    
    cur = conn.execute(sql_select, (cutoff_date,))
    rows = cur.fetchall()
    ids = [r[0] for r in rows]
    count = len(ids)
    
    if dry_run:
        print(f"Dry run: Found {count} expired/zero-price markets to delete.")
        return count

    if count > 0:
        # Delete using ids
        placeholders = ','.join('?' * len(ids))
        conn.execute(f'DELETE FROM market_data WHERE id IN ({placeholders})', ids)
        conn.commit()
        print(f"Deleted {count} expired/zero-price markets.")
    else:
        print("No expired/zero-price markets found.")
        
    return count

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    delete_expired_markets(args.dry_run)

if __name__ == '__main__':
    main()
