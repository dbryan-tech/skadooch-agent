#!/bin/bash
set -e

echo "Starting Skadooch Container..."

# Log directory setup
mkdir -p /app/reports /app/artifacts

# Start the trading agent in the background
# We respect the mode from the environment Variable
AGENT_MODE=${SKADOOCH_MODE:-paper}

echo "Starting Trading Agent in mode: $AGENT_MODE"
skadooch run \
  --mode "$AGENT_MODE" \
  --interval "${SKADOOCH_CYCLE_INTERVAL:-15}" \
  --pairs "${SKADOOCH_PAIRS:-BTCUSD,ETHUSD,SOLUSD,XRPUSD,AVAXUSD,LINKUSD}" \
  --cash "${SKADOOCH_STARTING_CASH:-50000}" \
  --log-file /app/reports/run.log &

AGENT_PID=$!
echo "Trading agent started (PID: $AGENT_PID)"

# Start the API server in foreground
echo "Starting FastAPI Dashboard..."
skadooch serve-api --host 0.0.0.0 --port 8000 &
API_PID=$!
echo "API server started (PID: $API_PID)"

# Trap signals for clean shutdown
trap "kill -15 $AGENT_PID $API_PID; exit 0" SIGTERM SIGINT

# Wait for either to exit
wait -n $AGENT_PID $API_PID
