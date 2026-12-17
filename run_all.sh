#!/bin/bash
# Gold Scalper one-shot: control pull -> paper bot -> Exness demo sync -> publish.
# Fast single exec so the 1-minute cron does not backlog.
set -u
cd ~/workspace/gold-paper-bot || exit 1
exec 9>.run_all.lock
flock -n 9 || { echo "already running"; exit 0; }
git pull --ff-only -q 2>/dev/null || true
python3 bot.py
./run_exness_sync.sh
if ! git diff --quiet -- state.json exness.json; then
  git add state.json exness.json
  git -c user.name=VexorHQ -c user.email=vexordev@proton.me commit -qm "paper state" || true
  git pull --rebase -q 2>/dev/null || true
  git push -q 2>/dev/null || git push -q
fi
