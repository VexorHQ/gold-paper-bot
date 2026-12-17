#!/bin/bash
# Gold Scalper: mirror paper position onto Exness MT5 demo (live demo
# orders, ACC Junes 17 Dec 2026). Session token only, no password.
set -e
cd ~/workspace/gold-paper-bot
if ! (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null; then
  nohup python3 ~/workspace/mt5-exness/proxy_fwd.py \
    > ~/workspace/mt5-exness/proxy_fwd.log 2>&1 &
  sleep 2
fi
EXNESS_LIVE_ORDERS=1 timeout 120 .venv/bin/python exness_adapter.py sync
