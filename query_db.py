import sqlite3

db = r'logs\ninjakng.db'
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

# List tables
cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
tables = [r[0] for r in cur.fetchall()]
print("=== TABLES ===")
for t in tables:
    print(" ", t)

# Check each table schema and recent rows
for table in tables:
    print(f"\n=== {table.upper()} SCHEMA ===")
    cur.execute(f"PRAGMA table_info({table})")
    cols = cur.fetchall()
    for c in cols:
        print(f"  {c['name']} ({c['type']})")

    cur.execute(f"SELECT COUNT(*) FROM {table}")
    count = cur.fetchone()[0]
    print(f"  Total rows: {count}")

    if count > 0:
        # Try to get rows from last 24h using any timestamp-like column
        ts_cols = [c['name'] for c in cols if any(x in c['name'].lower() for x in ['time', 'date', 'at', 'created'])]
        if ts_cols:
            ts_col = ts_cols[0]
            try:
                cur.execute(f"SELECT * FROM {table} ORDER BY {ts_col} DESC LIMIT 20")
                rows = cur.fetchall()
                print(f"  --- Last 20 rows (by {ts_col}) ---")
                for row in rows:
                    print("  ", dict(row))
            except Exception as e:
                print(f"  Error fetching: {e}")
        else:
            cur.execute(f"SELECT * FROM {table} LIMIT 10")
            rows = cur.fetchall()
            print(f"  --- Sample rows ---")
            for row in rows:
                print("  ", dict(row))

conn.close()
