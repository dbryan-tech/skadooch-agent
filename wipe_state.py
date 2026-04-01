import sqlite3

ledger_path = "c:/Users/HP/Desktop/AI TRADING AGENT/skadooch/.data/ledger.sqlite"
conn = sqlite3.connect(ledger_path)
c = conn.cursor()
c.execute("DELETE FROM portfolio_state")
conn.commit()
print("Wiped legacy portfolio_state for Hyper-Scalper restart")
