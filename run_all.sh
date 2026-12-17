#!/bin/bash
# Gold Scalper v2 one-shot: pull control -> Exness feed (latest candles+
# balance) -> bot signals on Exness data -> mirror demo -> publish.
set -u
cd ~/workspace/gold-paper-bot || exit 1
exec 9>.run_all.lock
flock -n 9 || { echo "already running"; exit 0; }
git pull --ff-only -q 2>/dev/null || true
if ! (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null; then
  nohup python3 ~/workspace/mt5-exness/proxy_fwd.py > ~/workspace/mt5-exness/proxy_fwd.log 2>&1 &
  sleep 2
fi
EXNESS_LIVE_ORDERS=1 timeout 120 .venv/bin/python exness_adapter.py all || python3 bot.py
python3 -c "import json;json.dump({'state':json.load(open('state.json')),'exness':json.load(open('exness.json'))},open('dashboard.json','w'))" 2>/dev/null || true
if ! git diff --quiet -- state.json exness.json dashboard.json; then
  git add state.json exness.json dashboard.json
  git -c user.name=VexorHQ -c user.email=vexordev@proton.me commit -qm "gold scalper state" || true
  git pull --rebase -q 2>/dev/null || true
  git push -q 2>/dev/null || git push -q
fi
