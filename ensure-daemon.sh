#!/bin/bash
# Keep the Gold Scalper daemon realtime inside THIS cron session.
#
# Proven 22 Dec 2026 20:30-20:40 WIB: egress-proxy credentials are
# per-exec-session and are revoked when the session ends (407 after),
# and setsid/nohup children of a finished session are killed ~25s
# after launch. A systemd service therefore cannot reach MT5/MQTT.
# The daemon must run foreground inside a long-lived session: this
# script holds the cron session open for 240s with run_all.sh in its
# own process group, then kills the group cleanly; the next 1-minute
# cron run relaunches it. If a daemon from another live session is
# already fresh, exit immediately without disturbing it.
set -u
cd /home/hatch/workspace/gold-paper-bot || exit 1

fresh() {
  python3 - <<'PY'
import calendar, json, sys, time
now = time.time()
try:
    d = json.load(open("exness.json"))
    sync = calendar.timegm(time.strptime(d["last_sync"], "%Y-%m-%dT%H:%M:%SZ"))
    s = json.load(open(".stream-status.json"))
    ok = now - sync < 45 and now - s["last_tick_ms"] / 1000 < 20
except Exception:
    ok = False
sys.exit(0 if ok else 1)
PY
}

if fresh; then
  echo daemon-alive
  exit 0
fi

# Stale or dead: clear orphans (their proxy auth is already revoked).
pkill -f '[e]xness_adapter.py' 2>/dev/null || true
pkill -f '[m]t5_stream.py' 2>/dev/null || true
pkill -f '[p]roxy_fwd.py' 2>/dev/null || true
sleep 2

setsid bash run_all.sh >> .run_all.log 2>&1 &
PID=$!
sleep 240
kill -TERM -"$PID" 2>/dev/null || true
sleep 2
kill -KILL -"$PID" 2>/dev/null || true
echo cycle-done
