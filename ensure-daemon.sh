#!/bin/bash
# Keep the Gold Scalper daemon realtime inside THIS cron session.
#
# Proven 22 Dec 2026 20:30-20:40 WIB: egress-proxy credentials are
# per-exec-session and are revoked when the session ends (407 after),
# and setsid/nohup children of a finished session are killed ~25s
# after launch. A systemd service therefore cannot reach MT5/MQTT.
# The daemon must run foreground inside a long-lived session: this
# script holds the cron session open for 540s with run_all.sh in its
# own process group, then kills the group cleanly.
#
# Handover (23 Dec 2026 23:52 WIB, Junes: web tidak realtime): the old
# 240s hold + fresh thresholds (sync<45s) left a ~90s stale gap every
# ~5 min -- the session died, the next 1-min cron still saw sync<45s
# and exited daemon-alive, and only the cron after that relaunched.
# Now a cron run takes over BEFORE the holding session expires:
# fresh requires sync<30s, tick<15s AND session age<420s, so a new
# session relaunches the daemon at ~7 min while the old holder still
# has ~2 min left. The old holder's final kill only targets its own
# (already replaced) process group.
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
    started = float(open(".daemon-session-start").read().strip())
    ok = (now - sync < 30 and now - s["last_tick_ms"] / 1000 < 15
          and now - started < 420)
except Exception:
    ok = False
sys.exit(0 if ok else 1)
PY
}

if fresh; then
  echo daemon-alive
  exit 0
fi

# Stale, dead, or due for handover: clear orphans (their proxy auth
# is revoked or about to be), then relaunch inside this session.
pkill -f '[e]xness_adapter.py' 2>/dev/null || true
pkill -f '[m]t5_stream.py' 2>/dev/null || true
pkill -f '[p]roxy_fwd.py' 2>/dev/null || true
sleep 2

date +%s > .daemon-session-start
setsid bash run_all.sh >> .run_all.log 2>&1 &
PID=$!
sleep 540
kill -TERM -"$PID" 2>/dev/null || true
sleep 2
kill -KILL -"$PID" 2>/dev/null || true
echo cycle-done
