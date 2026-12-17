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
SYMBOL = os.environ.get("MT5_SYMBOL", "XAUUSDm")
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


def main():
    import exness_adapter as ea
    import mqtt_control as mq
    pub = Publisher()
    stats = {"ticks": 0, "published": 0, "started": int(time.time()),
             "last_tick_ms": 0, "last_bid": None, "last_ask": None}
    seq = [0]
    last_sent = [0.0, None, None]  # time, bid, ask
    pending = [None]  # newest tick held by the 50ms coalesce window
    pending_timer = [None]

    def write_status():
        tmp = STATUS + ".tmp"
        with open(tmp, "w") as f:
            json.dump({**stats, "pid": os.getpid(),
                       "updated": int(time.time())}, f)
        os.replace(tmp, STATUS)

    def on_tick(t):
        if getattr(t, "symbol", "") != SYMBOL:
            return
        now = time.time()
        stats["ticks"] += 1
        stats["last_tick_ms"] = int(now * 1000)
        stats["last_bid"], stats["last_ask"] = t.bid, t.ask
        # Forward every distinct tick; coalesce bursts <50ms to the
        # newest (browser cannot paint faster anyway).
        if t.bid == last_sent[1] and t.ask == last_sent[2]:
            return
        if now - last_sent[0] < 0.05:
            pending[0] = t  # trailing edge: send newest after window
            if pending_timer[0] is None:
                def _flush():
                    pending_timer[0] = None
                    pt, pending[0] = pending[0], None
                    if pt is not None:
                        last_sent[0] = 0.0
                        on_tick(pt)
                pending_timer[0] = threading.Timer(0.06, _flush)
                pending_timer[0].daemon = True
                pending_timer[0].start()
            return
        seq[0] += 1
        payload = json.dumps({
            "bid": t.bid, "ask": t.ask, "last": t.last,
            "spread": round(t.ask - t.bid, 3),
            "ts": t.timestamp, "seq": seq[0],
            "recv_ms": int(now * 1000), "symbol": SYMBOL, "session": SESSION,
        }).encode()
        if pub.publish(mq.TICK_TOPIC, payload):
            stats["published"] += 1
            last_sent[0], last_sent[1], last_sent[2] = now, t.bid, t.ask

    while True:
        try:
            c = ea.connect()
            try:
                c.init_trading()
            except Exception as e:
                log("init_trading:", e)
            c.get_symbols()
            c.subscribe_by_name(SYMBOL)
            c.on_tick(on_tick)
            c.start_tick_listener()
            log("MT5 tick listener live", SYMBOL)
            last_retain = 0
            while True:
                time.sleep(2)
                write_status()
                # Retained latest tick every 10s: a freshly opened
                # dashboard shows the MT5 price instantly.
                if time.time() - last_retain > 10 and stats["last_bid"]:
                    last_retain = time.time()
                    seq[0] += 1
                    pub.publish(mq.TICK_TOPIC, json.dumps({
                        "bid": stats["last_bid"], "ask": stats["last_ask"],
                        "spread": round(stats["last_ask"] - stats["last_bid"], 3),
                        "seq": seq[0], "recv_ms": stats["last_tick_ms"],
                        "symbol": SYMBOL, "session": SESSION, "retained": True}).encode(),
                        retain=True)
                if time.time() * 1000 - stats["last_tick_ms"] > 20000 \
                        and stats["ticks"] > 0:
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
