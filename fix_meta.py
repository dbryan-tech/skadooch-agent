import sqlite3
import json

ledger_path = "c:/Users/HP/Desktop/AI TRADING AGENT/skadooch/.data/ledger.sqlite"
conn = sqlite3.connect(ledger_path)
c = conn.cursor()
c.execute("SELECT payload FROM portfolio_state WHERE state_id = 'default'")
row = c.fetchone()
if row:
    state = json.loads(row[0])
    meta = state.get("position_meta", {})
    costs = state.get("position_costs", {})
    for symbol, pm in meta.items():
        cost = costs.get(symbol, 0.0)
        risk_unit = pm.get("risk_unit", 0.0)
        if cost and risk_unit:
            pm["take_profit_1_price"] = round(cost + (risk_unit * 0.35), 6)
            pm["take_profit_2_price"] = round(cost + (risk_unit * 0.70), 6)
            pm["stop_price"] = round(cost - (risk_unit * 0.8), 6)
            
    c.execute("UPDATE portfolio_state SET payload = ? WHERE state_id = 'default'", (json.dumps(state),))
    conn.commit()
    print("Updated all legacy position meta targets to micro-scalping thresholds (0.35x TP1).")

