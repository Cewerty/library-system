# Gunicorn configuration for OPS-01 production test profile.
# Sync-only runtime per ADR-0004; budgets are finite and must be measured on
# the actual VPS before HARD-01/02 claims.
#
# Test-profile rationale (1-2 vCPU, 2 GB RAM VPS):
# - 2 sync workers x 1 thread: bounded CPU/RAM; Argon2id is CPU-bound and is not
#   helped by thread oversubscription. No gthread/gevent worker classes.
# - Each worker holds at most 1 in-flight request and at most 1 DB connection
#   at a time (base.py CONN_MAX_AGE=0); concurrent DB connections from app <= 2
#   plus one short-lived release/ops connection. PostgreSQL max_connections=40.
# - Redis pool defaults in accounts.rate_limit: max 32 sockets per worker,
#   2 s connect/read timeout; 2 workers => <= 64 client connections, while
#   Valkey --maxclients 128 bounds the server.
# - timeout 30 s matches Caddy response_header_timeout 30 s; graceful 30 s fits
#   app stop_grace_period 35 s. max_requests bounds worker RSS drift.

bind = "0.0.0.0:8000"
workers = 2
worker_class = "sync"
threads = 1
timeout = 30
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 100
preload_app = False

# Only Caddy is allowed to supply X-Forwarded-* metadata. Gunicorn itself must
# not rewrite REMOTE_ADDR/scheme from forwarded headers; Django's trusted-proxy
# middleware validates the Caddy network CIDR and single X-Forwarded-For IP.
forwarded_allow_ips = ""

# Access logs are JSON in Caddy; disable Gunicorn's plain-text access log to
# avoid duplicate non-JSON lines and query strings in logs. Application logs
# use structlog JSON stdout (Foundation logging patch).
accesslog = None
errorlog = "-"
loglevel = "warning"
capture_output = False

# Worker heartbeat files go to the read-only-root tmpfs in Compose.
worker_tmp_dir = "/tmp"

# Explicit request limits (Gunicorn defaults made visible in config).
limit_request_line = 4094
limit_request_fields = 100
limit_request_field_size = 8190
