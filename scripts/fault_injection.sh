#!/usr/bin/env bash
# Fault-injection scenarios against a RUNNING stack (default: docker compose on localhost:8080).
#
#   bash scripts/fault_injection.sh                 # docker compose stack
#   HOOKS=path/to/hooks.sh bash scripts/fault_injection.sh   # any other stack (see hooks-compose.sh)
#
# Needs only bash, curl, grep, sed (works in Git Bash on Windows, WSL, Linux, macOS).
# Writes a log to reports/fault-injection-<UTC timestamp>.log and exits 1 if any check fails.
set -u

BASE="${BASE:-http://localhost:8080}"
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@campus.kz}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-Admin12345!}"
HERE="$(cd "$(dirname "$0")" && pwd)"
HOOKS="${HOOKS:-$HERE/hooks-compose.sh}"
# shellcheck source=hooks-compose.sh
source "$HOOKS"

mkdir -p "$HERE/../reports"
LOG="$HERE/../reports/fault-injection-$(date -u +%Y%m%dT%H%M%SZ).log"
PASS=0
FAIL=0

log()   { echo "$*" | tee -a "$LOG"; }
check() { # check <description> <expected> <actual>
  if [ "$2" = "$3" ]; then PASS=$((PASS + 1)); log "  PASS  $1 (got $3)";
  else FAIL=$((FAIL + 1)); log "  FAIL  $1 (expected $2, got $3)"; fi
}
json_field() { sed -n "s/.*\"$1\":\"\{0,1\}\([^\",}]*\).*/\1/p"; }

login() {
  curl -s -X POST "$BASE/auth/login" -H 'Content-Type: application/json' \
    -d "{\"email\":\"$1\",\"password\":\"$2\"}" | json_field access_token
}

wait_healthy() {
  for _ in $(seq 1 60); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health")" = "200" ] && return 0
    sleep 1
  done
  return 1
}

# POST /bookings. Prints "<http_code> <body>"
book() { # book <token> <idempotency-key> <room_id> <start HH:MM> <end HH:MM>
  curl -s --max-time 20 -w ' %{http_code}' -X POST "$BASE/bookings" \
    -H "Authorization: Bearer $1" -H "Idempotency-Key: $2" -H 'Content-Type: application/json' \
    -d "{\"room_id\":$3,\"title\":\"Fault test\",\"attendees\":2,\"starts_at\":\"${DAY}T$4:00+05:00\",\"ends_at\":\"${DAY}T$5:00+05:00\"}"
}
code_of() { echo "$1" | awk '{print $NF}'; }

RUN="$(date -u +%H%M%S)"
DAY="$(date -u -d '+2 days' +%F 2>/dev/null || date -u -v+2d +%F)"

log "# Fault injection run $(date -u +%FT%TZ)"
log "# target=$BASE hooks=$(basename "$HOOKS") booking day=$DAY"
log ""

wait_healthy || { log "stack is not healthy at $BASE"; exit 1; }
ADMIN=$(login "$ADMIN_EMAIL" "$ADMIN_PASSWORD")
[ -n "$ADMIN" ] || { log "admin login failed"; exit 1; }

# A fresh room per run, so the script can be re-run without leftovers interfering.
ROOM=$(curl -s -X POST "$BASE/admin/rooms" -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' \
  -d "{\"building_id\":1,\"number\":\"FI-$RUN\",\"capacity\":30}" | json_field id)
log "test room id=$ROOM"

USERS=()
for i in $(seq 1 10); do
  email="fi-$RUN-$i@test.kz"
  curl -s -o /dev/null -X POST "$BASE/auth/register" -H 'Content-Type: application/json' \
    -d "{\"email\":\"$email\",\"password\":\"Passw0rd1\",\"full_name\":\"Fault User $i\"}"
  USERS+=("$(login "$email" Passw0rd1)")
done

log ""
log "== 1. Load balancing: 8 x GET /health"
INSTANCES=$(for _ in $(seq 1 8); do curl -s "$BASE/health" | json_field instance; echo; done | grep -v "^$" | sort | uniq -c)
log "$INSTANCES"
check "requests spread over >= 2 replicas" "yes" "$([ "$(echo "$INSTANCES" | wc -l)" -ge 2 ] && echo yes || echo no)"

log ""
log "== 2. Race: 10 different users book the same slot at the same moment"
TMP="$(mktemp -d)"
for i in "${!USERS[@]}"; do
  ( book "${USERS[$i]}" "race-$RUN-$i" "$ROOM" 10:00 11:00 > "$TMP/$i.part"; mv "$TMP/$i.part" "$TMP/$i" ) &
done
# Poll for results instead of a bare `wait`: in Git Bash on Windows `wait` can hang on background
# native processes (curl.exe) even after they exited. Every curl has --max-time 20, so 40 s is enough.
for _ in $(seq 1 80); do
  [ "$(ls "$TMP" | grep -vc '\.part$')" -ge "${#USERS[@]}" ] && break
  sleep 0.5
done
for f in "$TMP"/*; do log "    $(basename "$f"): $(tail -c 90 "$f")"; done
WINNERS=$(for f in "$TMP"/*; do code_of "$(cat "$f")"; done | grep -c '^201$')
TAKEN=$(grep -l 'SLOT_TAKEN' "$TMP"/* | wc -l | tr -d ' ')
check "exactly one 201 Created" "1" "$WINNERS"
check "all others 409 SLOT_TAKEN" "9" "$TAKEN"

log ""
log "== 3. Client retry after a lost response (same Idempotency-Key)"
R1=$(book "${USERS[0]}" "retry-$RUN" "$ROOM" 12:00 13:00)
R2=$(book "${USERS[0]}" "retry-$RUN" "$ROOM" 12:00 13:00)
check "first attempt" "201" "$(code_of "$R1")"
check "retry returns the same booking id" "$(echo "$R1" | json_field id)" "$(echo "$R2" | json_field id)"

log ""
log "== 4. One backend replica dies"
hook_stop_replica
sleep 2
OK=0
for _ in $(seq 1 10); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/rooms/$ROOM" -H "Authorization: Bearer ${USERS[1]}")" = "200" ] && OK=$((OK + 1))
done
check "10/10 reads succeed via the surviving replica" "10" "$OK"
R=$(book "${USERS[1]}" "replica-down-$RUN" "$ROOM" 13:00 14:00)
check "writes still succeed" "201" "$(code_of "$R")"
hook_start_replica
wait_healthy

log ""
log "== 5. Redis (cache) goes down -> fail-open to PostgreSQL"
hook_stop_redis
sleep 1
S=$(curl -s "$BASE/rooms/$ROOM/schedule?date=$DAY" -H "Authorization: Bearer ${USERS[2]}")
check "schedule still served" "db" "$(echo "$S" | json_field source)"
R=$(book "${USERS[2]}" "redis-down-$RUN" "$ROOM" 14:00 15:00)
check "booking still works without Redis" "201" "$(code_of "$R")"
R=$(book "${USERS[3]}" "redis-down-b-$RUN" "$ROOM" 14:00 15:00)
check "double booking still refused without Redis" "409" "$(code_of "$R")"
hook_start_redis
sleep 2
curl -s -o /dev/null "$BASE/rooms/$ROOM/schedule?date=$DAY" -H "Authorization: Bearer ${USERS[2]}"
S=$(curl -s "$BASE/rooms/$ROOM/schedule?date=$DAY" -H "Authorization: Bearer ${USERS[2]}")
check "cache is used again after Redis returns" "cache" "$(echo "$S" | json_field source)"

log ""
log "== 6. PostgreSQL goes down -> CP: refuse with 503, then retry safely"
hook_stop_db
sleep 2
R=$(book "${USERS[4]}" "db-down-$RUN" "$ROOM" 15:00 16:00)
check "write refused while DB is down" "503" "$(code_of "$R")"
check "health reports 503" "503" "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health")"
hook_start_db
wait_healthy && log "  stack healthy again"
R1=$(book "${USERS[4]}" "db-down-$RUN" "$ROOM" 15:00 16:00)
R2=$(book "${USERS[4]}" "db-down-$RUN" "$ROOM" 15:00 16:00)
check "client retry after recovery succeeds" "201" "$(code_of "$R1")"
check "second retry replays, no duplicate" "$(echo "$R1" | json_field id)" "$(echo "$R2" | json_field id)"

log ""
log "== 7. Consistency check: no overlapping active bookings in the test room"
SCHED=$(curl -s "$BASE/rooms/$ROOM/schedule?date=$DAY" -H "Authorization: Bearer ${USERS[0]}")
COUNT=$(echo "$SCHED" | grep -o '"booking_id"' | wc -l | tr -d ' ')
check "busy intervals (10-11, 12-13, 13-14, 14-15, 15-16)" "5" "$COUNT"

rm -rf "$TMP"
log ""
log "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
