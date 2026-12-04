#!/usr/bin/env bash
# Failure hooks for the docker compose stack, used by fault_injection.sh.
# Run from the repository root (where docker-compose.yml is).

hook_stop_replica() {
  VICTIM="$(docker compose ps -q backend | head -n 1)"
  log "  [hook] docker stop ${VICTIM:0:12} (one backend replica)"
  docker stop "$VICTIM" >/dev/null
}
hook_start_replica() {
  log "  [hook] docker start ${VICTIM:0:12}"
  docker start "$VICTIM" >/dev/null
}
hook_stop_redis()  { log "  [hook] docker compose stop redis"; docker compose stop redis >/dev/null 2>&1; }
hook_start_redis() { log "  [hook] docker compose start redis"; docker compose start redis >/dev/null 2>&1; }
hook_stop_db()     { log "  [hook] docker compose stop db"; docker compose stop db >/dev/null 2>&1; }
hook_start_db()    { log "  [hook] docker compose start db"; docker compose start db >/dev/null 2>&1; }
