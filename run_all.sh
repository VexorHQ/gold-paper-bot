#!/bin/bash
# Gold Scalper v2 one-shot: pull control -> Exness feed (latest candles+
# balance) -> bot signals on Exness data -> mirror demo -> publish.
set -u
cd ~/workspace/gold-paper-bot || exit 1
exec 9>.run_all.lock
flock -n 9 || { echo "already running"; exit 0; }
# NEVER reset control.json: that resurrected START after a dashboard STOP.
# git pull every cycle was seconds of lag; MQTT control is primary.
if [ ! -f .last_pull ] || [ $(( $(date +%s) - $(stat -c %Y .last_pull) )) -gt 120 ]; then
  timeout 20 git pull --ff-only -q 2>/dev/null || true
  touch .last_pull
fi
T_START=$(date +%s)
# Control read in parallel with the adapter (bot reads control.json
# seconds later); serially it added ~3-10s of lag every cycle.
timeout 15 python3 mqtt_control.py sync >/dev/null 2>&1 || true
if ! (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null; then
  nohup python3 ~/workspace/mt5-exness/proxy_fwd.py > ~/workspace/mt5-exness/proxy_fwd.log 2>&1 9>&- &
  sleep 2
fi
# True realtime tick daemon watchdog: persistent MT5 tick -> MQTT stream.
if ! pgrep -f "[m]t5_stream.py" >/dev/null 2>&1; then
  nohup .venv/bin/python mt5_stream.py >> .stream.log 2>&1 9>&- &
elif [ -f .stream-status.json ] && [ $(( $(date +%s) - $(stat -c %Y .stream-status.json) )) -gt 30 ]; then
  pkill -f "[m]t5_stream.py" || true
  sleep 1
  nohup .venv/bin/python mt5_stream.py >> .stream.log 2>&1 9>&- &
fi
# No paper-only fallback on adapter failure: opening paper without
# MT5 mirror desyncs bot vs demo. Next cycle retries.
EXNESS_LIVE_ORDERS=1 timeout 60 .venv/bin/python exness_adapter.py all >> .adapter.log 2>&1 || { rc=$?; echo "$(date -u +%FT%TZ) adapter failed rc=$rc" >> .adapter.log; }
echo "$(date -u +%FT%TZ) total_s=$(( $(date +%s) - T_START ))" >> .timing.log
tail -n 200 .timing.log > .timing.tmp && mv .timing.tmp .timing.log
tail -c 200000 .adapter.log > .adapter.tmp && mv .adapter.tmp .adapter.log
python3 -c "
import json,os
d={'state':json.load(open('state.json')),'exness':json.load(open('exness.json'))}
try: d['state_btc']=json.load(open('state_btc.json'))
except Exception: pass
json.dump(d,open('dashboard.json.tmp','w'));os.replace('dashboard.json.tmp','dashboard.json')" 2>/dev/null || true
# Publish state to the `state` branch only: committing state to main every
# ~30s saturates GitHub Pages builds and the dashboard code never deploys.
WT=~/workspace/gold-paper-bot-state
# Dashboard now streams via MQTT; GitHub state branch is fallback only,
# publish at most once a minute instead of blocking every cycle.
if [ -f .last_publish ] && [ $(( $(date +%s) - $(stat -c %Y .last_publish) )) -lt 60 ]; then
  exit 0
fi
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
    if git -C "$WT" push -q origin state 2>/dev/null || git -C "$WT" push -q origin state; then
      touch .last_publish
    fi
  else
    touch .last_publish
  fi
fi
