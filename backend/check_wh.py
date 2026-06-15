import sqlite3

wh  = sqlite3.connect("warehouse.db")
src = sqlite3.connect("bank.db")
wh.row_factory = src.row_factory = sqlite3.Row

total   = wh.execute("SELECT COUNT(*) FROM dim_client").fetchone()[0]
current = wh.execute("SELECT COUNT(*) FROM dim_client WHERE is_current=1").fetchone()[0]
bank    = src.execute("SELECT COUNT(*) FROM clients").fetchone()[0]

print(f"bank.db clients        : {bank}")
print(f"dim_client total rows  : {total}")
print(f"dim_client is_current=1: {current}")

print("\nEarliest 5 rows (pre-STB):")
for r in wh.execute("SELECT client_sk, full_name, cin, etl_loaded_at FROM dim_client ORDER BY client_sk LIMIT 5").fetchall():
    print(f"  sk={r['client_sk']}  name={r['full_name']}  cin={r['cin']}  loaded={r['etl_loaded_at'][:10]}")

print("\nLatest 5 rows (STB):")
for r in wh.execute("SELECT client_sk, full_name, cin, etl_loaded_at FROM dim_client ORDER BY client_sk DESC LIMIT 5").fetchall():
    print(f"  sk={r['client_sk']}  name={r['full_name']}  cin={r['cin']}  loaded={r['etl_loaded_at'][:10]}")

wh.close()
src.close()
