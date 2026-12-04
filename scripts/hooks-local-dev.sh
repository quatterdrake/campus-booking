#!/usr/bin/env bash
# Hooks used to produce the committed reports/fault-injection-*.log in the development container
# (no Docker Hub access there): same topology as docker-compose.yml, but processes instead of containers.
# Local (non-docker) stack: 2 uvicorn replicas behind nginx, PostgreSQL 16 via pg_ctl, Redis on :6390
PGBIN=/usr/lib/postgresql/16/bin
hook_stop_replica()  { log "  [hook] kill replica-1 (pid $(cat /tmp/stack/replica-1.pid))"; kill "$(cat /tmp/stack/replica-1.pid)"; }
hook_start_replica() { log "  [hook] start replica-1"; /tmp/stack/start_replica.sh 1 8001; sleep 3; }
hook_stop_redis()    { log "  [hook] redis-cli shutdown"; redis-cli -p 6390 shutdown nosave >/dev/null 2>&1; }
hook_start_redis()   { log "  [hook] redis-server start"; redis-server --port 6390 --save "" --appendonly no --daemonize yes >/dev/null; }
pgctl() { if [ "$(id -u)" = 0 ]; then su postgres -c "$PGBIN/pg_ctl -D /tmp/pg/data $*"; else $PGBIN/pg_ctl -D /tmp/pg/data "$@"; fi; }
hook_stop_db()       { log "  [hook] pg_ctl stop -m fast"; pgctl "stop -m fast" >/dev/null; }
hook_start_db()      { log "  [hook] pg_ctl start"; pgctl "-o '-p 5433 -k /tmp/pg' -l /tmp/pg/log start" >/dev/null; }
