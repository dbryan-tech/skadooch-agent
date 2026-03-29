# Setup Runbook

1. Create a Python virtual environment and install `.[dev]`
2. Install Node dependencies in `chain/`
3. Copy `.env.example` to `.env` and fill in live config values
4. Keep Kraken auth inside WSL and point `SKADOOCH_KRAKEN_COMMAND` to the installed binary if needed
5. On this machine, the detected Kraken binary path is `/home/hp/.cargo/bin/kraken`
6. Run tests before enabling any autonomous workflow
