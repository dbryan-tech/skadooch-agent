# ============================================================================
# Stage 1: Builder — install dependencies and build the project
# ============================================================================
FROM python:3.11-slim AS builder

WORKDIR /build

# System dependencies for building
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
COPY src/ src/

RUN pip install --no-cache-dir build setuptools wheel
RUN pip install --no-cache-dir .

# ============================================================================
# Stage 2: Runtime — lean production image with Kraken CLI
# ============================================================================
FROM python:3.11-slim AS runtime

WORKDIR /app

# Install runtime system dependencies + Kraken CLI
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    jq \
    && rm -rf /var/lib/apt/lists/*

# Install Kraken CLI binary
# The Kraken CLI is distributed as a standalone binary from GitHub
RUN ARCH=$(dpkg --print-architecture) && \
    curl -fsSL "https://github.com/krakenfx/kraken-cli/releases/latest/download/kraken-linux-${ARCH}" \
         -o /usr/local/bin/kraken || \
    curl -fsSL "https://github.com/krakenfx/kraken-cli/releases/latest/download/kraken-linux-amd64" \
         -o /usr/local/bin/kraken && \
    chmod +x /usr/local/bin/kraken && \
    echo "Kraken CLI installed" || echo "WARNING: Kraken CLI install failed — will use REST fallback"

# Copy installed Python packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application source
COPY src/ src/
COPY pyproject.toml .

# Create directories for runtime data
RUN mkdir -p /app/artifacts /app/reports /app/.data

# Copy entrypoint script
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# Non-root user for security
RUN useradd --create-home --shell /bin/bash skadooch && \
    chown -R skadooch:skadooch /app
USER skadooch

# Expose FastAPI port
EXPOSE 8000

# Health check — verifies the API is responding
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Default command
CMD ["/app/entrypoint.sh"]
