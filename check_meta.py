import sqlite3
import json
import sys

ledger_path = "c:/Users/HP/Desktop/AI TRADING AGENT/skadooch/.data/ledger.sqlite"
conn = sqlite3.connect(ledger_path)
c = conn.cursor()
c.execute("SELECT payload FROM portfolio_state WHERE state_id = 'default'")
row = c.fetchone()
if not row:
    print("NO ROW")
    sys.exit(0)

state = json.loads(row[0])
print(json.dumps(state.get("position_meta", {}).get("SOLUSD", {}), indent=2))
