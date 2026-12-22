#!/bin/bash
# Gold Scalper v2 daemon launcher: pull control -> persistent adapter
# daemon (ONE MT5 connection, back-to-back feed/bot/sync cycles) ->
# background state publish. Cron relaunches this every 5m; flock makes
# extra launches exit while the daemon holds the lock, and the first
# launch after the daemon exits (25m refresh / code change / VM
# replacement) restarts it within one cron window.
set -u
cd ~/workspace/gold-paper-bot || exit 1
# Watchdog first: flock-exit used to skip stream/proxy checks for
# the daemon's whole 25m life; a dead stream killed dashboard STOP.
if ! (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null; then
  nohup python3 ~/workspace/mt5-exness/proxy_fwd.py > ~/workspace/mt5-exness/proxy_fwd.log 2>&1 &
  sleep 2
fi
if ! pgrep -f "[m]t5_stream.py" >/dev/null 2>&1; then
  nohup .venv/bin/python mt5_stream.py >> .stream.log 2>&1 &
elif [ -f .stream-status.json ] && python3 -c "import json,sys,time; s=json.load(open('.stream-status.json')); sys.exit(0 if time.time()-s.get('last_tick_ms',0)/1000>30 else 1)"; then
  pkill -f "[m]t5_stream.py" || true
  sleep 1
  nohup .venv/bin/python mt5_stream.py >> .stream.log 2>&1 &
fi
exec 9>.run_all.lock
flock -n 9 || { echo "already running"; exit 0; }
# NEVER reset control.json: that resurrected START after a dashboard STOP.
if [ ! -f .last_pull ] || [ $(( $(date +%s) - $(stat -c %Y .last_pull) )) -gt 120 ]; then
  timeout 20 git pull --ff-only -q 2>/dev/null || true
  touch .last_pull
fi
T_START=$(date +%s)
# Control read overlaps proxy/stream checks; bot reads control.json
# seconds later. Serially it added ~3-10s of lag every cycle.
timeout 15 python3 mqtt_control.py sync >/dev/null 2>&1 &
CTRL_PID=$!
if ! (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null; then
  nohup python3 ~/workspace/mt5-exness/proxy_fwd.py > ~/workspace/mt5-exness/proxy_fwd.log 2>&1 9>&- &
  sleep 2
fi
# True realtime tick daemon watchdog: persistent MT5 tick -> MQTT stream.
if ! pgrep -f "[m]t5_stream.py" >/dev/null 2>&1; then
  nohup .venv/bin/python mt5_stream.py >> .stream.log 2>&1 9>&- &
elif [ -f .stream-status.json ] && python3 -c "import json,sys,time; s=json.load(open('.stream-status.json')); sys.exit(0 if time.time()-s.get('last_tick_ms',0)/1000>30 else 1)"; then
  pkill -f "[m]t5_stream.py" || true
  sleep 1
  nohup .venv/bin/python mt5_stream.py >> .stream.log 2>&1 9>&- &
fi
# GitHub state-branch publish (dashboard fallback; MQTT is primary)
# runs in its own background loop so git push latency never blocks a
# trading cycle. Own flock: exactly one publisher at a time.
publish_once() {
  python3 -c "
import json,os,time
def slim(f):
 st=json.load(open(f));snap=dict(st.get('snapshot') or {});snap.pop('candles',None)
 out={k:st.get(k) for k in ('equity','position','positions','entries_today','day')}
 out['snapshot']=snap;return out
d={'state':slim('state.json'),'exness':json.load(open('exness.json')),'published_at':int(time.time())}
try: d['state_btc']=slim('state_btc.json')
except Exception: pass
json.dump(d,open('dashboard.json.tmp','w'));os.replace('dashboard.json.tmp','dashboard.json')" 2>/dev/null || true
  local WT=~/workspace/gold-paper-bot-state
  if [ ! -d "$WT/.git" ] && [ ! -f "$WT/.git" ]; then
    git fetch -q origin state 2>/dev/null || true
    git worktree add -q "$WT" state 2>/dev/null || git worktree add -q -b state "$WT" origin/state 2>/dev/null || true
  fi
  if [ -d "$WT" ]; then
    git -C "$WT" checkout -q state 2>/dev/null || git -C "$WT" checkout -q -B state 2>/dev/null || true
    git -C "$WT" branch -q --set-upstream-to=origin/state state 2>/dev/null || true
    cp state.json state_btc.json exness.json dashboard.json "$WT"/ 2>/dev/null || true
    if ! git -C "$WT" diff --quiet -- state.json state_btc.json exness.json dashboard.json; then
      git -C "$WT" add state.json state_btc.json exness.json dashboard.json
      git -C "$WT" -c user.name=VexorHQ -c user.email=vexordev@proton.me commit -qm "gold scalper state" || true
      git -C "$WT" pull --rebase -q 2>/dev/null || true
      git -C "$WT" push -q origin state 2>/dev/null || git -C "$WT" push -q origin state || true
    fi
  fi
}
(
  exec 8>.publish.lock
  flock -n 8 || exit 0
  while true; do publish_once; sleep 20; done
) >> .publish.log 2>&1 9>&- &
# Wait briefly for the control sync so a dashboard STOP lands before
# the first cycle; do not let a hung MQTT read block trading.
for _ in 1 2 3 4 5 6; do kill -0 $CTRL_PID 2>/dev/null || break; sleep 1; done
# No paper-only fallback on adapter failure: opening paper without
# MT5 mirror desyncs bot vs demo. Daemon reconnects internally and
# exits on code change / 25m refresh; cron relaunches it.
# Restart loop: daemon exits on code change / 25m session refresh /
# repeated connection failure; relaunch here in 2s instead of waiting
# for the next 5m cron window. Cron only revives this after VM death.
while true; do
  EXNESS_LIVE_ORDERS=1 timeout 1560 .venv/bin/python exness_adapter.py daemon >> .adapter.log 2>&1 || { rc=$?; echo "$(date -u +%FT%TZ) adapter daemon exited rc=$rc" >> .adapter.log; }
  tail -c 500000 .adapter.log > .adapter.tmp && mv .adapter.tmp .adapter.log
  sleep 2
done
echo "$(date -u +%FT%TZ) daemon_total_s=$(( $(date +%s) - T_START ))" >> .timing.log
tail -n 200 .timing.log > .timing.tmp && mv .timing.tmp .timing.log
tail -c 500000 .adapter.log > .adapter.tmp && mv .adapter.tmp .adapter.log
