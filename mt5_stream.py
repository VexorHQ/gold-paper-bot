#!/usr/bin/env python3
"""True realtime MT5 tick stream -> MQTT -> dashboard.

Persistent daemon: ONE MT5 connection held open, subscribed to
XAUUSDm. Every tick the Exness server pushes is forwarded immediately
over ONE persistent MQTT-over-WSS connection (EMQX) to the dashboard
tick topic. No polling, no foreign feed, no anchor/delta math: the
bid/ask on the page IS the MT5 tick.

Watchdog: run_all.sh (cron, every cycle) restarts this if dead, so it
survives VM replacement within one cron cycle.
"""
import json, os, sys, time, threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
STATUS = os.path.join(HERE, ".stream-status.json")
SYMBOLS = ["XAUUSDm", "BTCUSDm"]  # gold + BTC tick stream (pair selection)
SESSION = int(time.time() * 1000)  # dashboard resets tick seq on new session


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Publisher:
    """Persistent MQTT publisher (EMQX WSS) with reconnect."""

    def __init__(self):
        self.ws = None
        self.lock = threading.Lock()
        self.last_ping = 0

    def _connect(self):
        import mqtt_control as mq
        host, port, path = mq.BROKERS[0]
        ws = mq.WS(host, port, path)
        mq._connect(ws)
        self.ws = ws
        self.last_ping = time.time()
        log("mqtt connected", host)

    def publish(self, topic, data: bytes, retain=False):
        import mqtt_control as mq
        pkt = mq._packet(0x31 if retain else 0x30, mq._str(topic) + data)
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.ws is None:
                        self._connect()
                    if time.time() - self.last_ping > 20:
                        self.ws.send(mq._packet(0xC0, b""))  # PINGREQ
                        self.last_ping = time.time()
                    self.ws.send(pkt)
                    return True
                except Exception as e:
                    log("mqtt publish fail:", e)
                    try:
                        self.ws.sock.close()
                    except Exception:
                        pass
                    self.ws = None
                    if attempt == 2:
                        return False
        return False


def control_listener():
    """Live START/STOP + lot commands from dashboard (retained MQTT on
    public brokers proved unreliable for new topics; live delivery is
    instant). Writes control.json / lot.json with timestamp guard."""
    import struct
    import mqtt_control as mq
    while True:
        try:
            host, port, path = mq.BROKERS[0]
            ws = mq.WS(host, port, path)
            mq._connect(ws)
            ws.send(mq._packet(0x82, struct.pack(">H", 4)
                               + mq._str(mq.TOPIC) + b"\x00"
                               + mq._str(mq.LOT_TOPIC) + b"\x00"
                               + mq._str(mq.PAIR_TOPIC) + b"\x00"))
            ws.sock.settimeout(5)  # wake often so PINGREQ goes out before keepalive 30s
            buf = b""
            last_ping = time.time()
            while True:
                if time.time() - last_ping > 20:
                    ws.send(mq._packet(0xC0, b""))
                    last_ping = time.time()
                try:
                    buf += ws.recv()
                except TimeoutError:
                    continue  # idle wake: loop sends PINGREQ
                except Exception:
                    # socket.timeout is TimeoutError on py3.10+; other
                    # errors are real drops -> reconnect without the
                    # old 40s silent gap.
                    if "timed out" in str(sys.exc_info()[1]):
                        continue
                    raise
                while len(buf) >= 2:
                    mult, rl, i = 1, 0, 1
                    while i < len(buf):
                        rl += (buf[i] & 0x7F) * mult; mult *= 128; i += 1
                        if not buf[i-1] & 0x80:
                            break
                    if len(buf) < i + rl:
                        break
                    pkt, buf = buf[:i+rl], buf[i+rl:]
                    if pkt[0] >> 4 != 3:
                        continue
                    body = pkt[i:]
                    tlen = struct.unpack(">H", body[:2])[0]
                    topic = body[2:2+tlen].decode(errors="replace")
                    val = body[2+tlen:].decode(errors="replace")
                    parts = val.split(":")
                    try:
                        ts = int(parts[1]) if len(parts) > 1 else 0
                    except Exception:
                        ts = 0
                    if ts > int(time.time()) + 300:
                        continue
                    if topic == mq.TOPIC and parts[0] in ("start", "stop"):
                        cpath = os.path.join(HERE, "control.json")
                        cur = {}
                        try: cur = json.load(open(cpath))
                        except Exception: pass
                        if ts >= int(cur.get("ts") or 0):
                            mq.atomic_json(cpath,
                                {"enabled": parts[0] == "start",
                                 "updated_by": "dashboard-mqtt-live",
                                 "ts": ts}, indent=2)
                            log("control live:", parts[0])
                    elif topic == mq.PAIR_TOPIC and parts[0] in ("xau", "btc", "both"):
                        ppath = os.path.join(HERE, "pair.json")
                        cur = {}
                        try: cur = json.load(open(ppath))
                        except Exception: pass
                        if ts >= int(cur.get("ts") or 0):
                            mq.atomic_json(ppath, {"pair": parts[0], "ts": ts})
                            log("pair live:", parts[0])
                    elif topic == mq.LOT_TOPIC:
                        try:
                            lot = round(float(parts[0]), 2)
                        except Exception:
                            continue
                        if 0.01 <= lot <= 1.00:
                            lpath = os.path.join(HERE, "lot.json")
                            cur = {}
                            try: cur = json.load(open(lpath))
                            except Exception: pass
                            if ts >= int(cur.get("ts") or 0):
                                mq.atomic_json(lpath, {"lot": lot, "ts": ts})
                                log("lot live:", lot)
        except Exception as e:
            log("control listener reconnect:", e)
            time.sleep(3)


def main():
    import exness_adapter as ea
    import mqtt_control as mq
    pub = Publisher()
    threading.Thread(target=control_listener, daemon=True).start()
    stats = {"ticks": 0, "published": 0, "started": int(time.time()),
             "last_tick_ms": 0, "last_bid": None, "last_ask": None}
    last_payload = {s: None for s in SYMBOLS}  # per-symbol retained tick
    seq = [0]
    tick_lock = threading.Lock()
    # Per-symbol coalesce state: BTC ticks must never overwrite gold.
    last_sent = {s: [0.0, None, None] for s in SYMBOLS}
    pending = {s: None for s in SYMBOLS}
    pending_timer = {s: None for s in SYMBOLS}

    def write_status():
        tmp = STATUS + ".tmp"
        with open(tmp, "w") as f:
            json.dump({**stats, "pid": os.getpid(),
                       "updated": int(time.time())}, f)
        os.replace(tmp, STATUS)

    def on_tick(t, _flush=False):
        if getattr(t, "symbol", "") not in SYMBOLS:
            return
        with tick_lock:
            _on_tick_locked(t, _flush)

    def _on_tick_locked(t, _flush=False):
        now = time.time()
        if not _flush:
            stats["ticks"] += 1
        stats["last_tick_ms"] = int(now * 1000)
        if t.symbol == "XAUUSDm":
            stats["last_bid"], stats["last_ask"] = t.bid, t.ask
        # Forward every distinct tick; coalesce bursts <50ms to the
        # newest (browser cannot paint faster anyway).
        ls = last_sent[t.symbol]
        if t.bid == ls[1] and t.ask == ls[2]:
            return
        if now - ls[0] < 0.05:
            pending[t.symbol] = t
            if pending_timer[t.symbol] is None:
                def _flush(sym=t.symbol):
                    pending_timer[sym] = None
                    pt, pending[sym] = pending[sym], None
                    if pt is not None:
                        last_sent[sym][0] = 0.0
                        on_tick(pt, _flush=True)
                pending_timer[t.symbol] = threading.Timer(0.06, _flush)
                pending_timer[t.symbol].daemon = True
                pending_timer[t.symbol].start()
            return
        seq[0] += 1
        payload = json.dumps({
            "bid": t.bid, "ask": t.ask, "last": t.last,
            "spread": round(t.ask - t.bid, 3),
            "ts": t.timestamp, "seq": seq[0],
            "recv_ms": int(now * 1000), "symbol": t.symbol, "session": SESSION,
        }).encode()
        last_payload[t.symbol] = payload
        if pub.publish(mq.TICK_TOPIC, payload):
            stats["published"] += 1
            ls[0], ls[1], ls[2] = now, t.bid, t.ask

    while True:
        try:
            c = ea.connect()
            try:
                c.init_trading()
            except Exception as e:
                log("init_trading:", e)
            c.get_symbols()
            # ONE variadic subscribe: calling subscribe_by_name per
            # symbol REPLACES the previous subscription, so only the
            # last symbol (BTC) streamed and gold froze between the
            # ~25s adapter cycles (21 Dec 2026, last_bid stayed null).
            c.subscribe_by_name(*SYMBOLS)
            c.on_tick(on_tick)
            c.start_tick_listener()
            log("MT5 tick listener live", SYMBOLS)
            last_retain = 0
            connect_at = time.time()
            ticks_at_connect = stats["ticks"]
            while True:
                time.sleep(2)
                write_status()
                # Retained latest tick PER SYMBOL every 10s: a freshly
                # opened dashboard shows both MT5 prices instantly.
                # Old code retained only gold on the shared topic with
                # the global seq/recv_ms, so that stale gold tick
                # could overwrite a newer gold tick in BOTH mode.
                if time.time() - last_retain > 10:
                    last_retain = time.time()
                    for sym in SYMBOLS:
                        if last_payload[sym]:
                            pub.publish(mq.TICK_TOPICS[sym],
                                        last_payload[sym], retain=True)
                    # EMQX public broker does not retain the new
                    # subtopics (verified 21 Dec: publish ok, read
                    # empty), so also refresh the shared retained
                    # slot with the newest tick of either pair. The
                    # dashboard's per-symbol seq guard rejects it if
                    # a newer tick of that symbol already arrived.
                    newest = max(
                        (p for p in last_payload.values() if p),
                        key=lambda p: json.loads(p).get("recv_ms", 0),
                        default=None)
                    if newest:
                        pub.publish(mq.TICK_TOPIC, newest, retain=True)
                if (time.time() * 1000 - stats["last_tick_ms"] > 20000
                        and stats["ticks"] > 0) or (
                        stats["ticks"] == ticks_at_connect
                        and time.time() - connect_at > 20):
                    log("no tick 20s, reconnecting MT5")
                    break
            try:
                c.stop_tick_listener(); c.logout()
            except Exception:
                pass
        except Exception as e:
            log("stream error:", e)
        time.sleep(3)


if __name__ == "__main__":
    while True:  # supervisor: never die on MT5/MQTT drop
        try:
            main()
        except KeyboardInterrupt:
            raise
        except BaseException as e:
            log("stream supervisor restart:", repr(e))
            time.sleep(2)
