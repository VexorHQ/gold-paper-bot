#!/usr/bin/env python3
"""Direct START/STOP control via public MQTT retained message.

Dashboard (browser) publishes retained 'start'/'stop' over MQTT-over-WSS;
this module reads the retained value each bot run through the VM egress
proxy (HTTP CONNECT -> TLS -> WebSocket -> MQTT 3.1.1), stdlib only.
No token for the user; topic carries an unguessable suffix.
"""
import base64, hashlib, json, os, socket, ssl, struct, sys, threading, time
from urllib.parse import urlparse, unquote

TOPIC = "goldscalper/vexor/control/9f3ka7x2q8"
DASH_TOPIC = "goldscalper/vexor/dashboard/9f3ka7x2q8"
TICK_TOPIC = "goldscalper/vexor/tick/9f3ka7x2q8"
# Per-symbol retained tick topics: one retained slot on the shared
# topic could only ever hold ONE pair's last tick (gold), so a fresh
# dashboard in BOTH mode had no BTC price and stale gold retained
# ticks could overwrite newer ones (21 Dec 2026).
TICK_TOPICS = {"XAUUSDm": TICK_TOPIC + "/xau", "BTCUSDm": TICK_TOPIC + "/btc"}
LOT_TOPIC = "goldscalper/vexor/lot/9f3ka7x2q8"
PAIR_TOPIC = "goldscalper/vexor/pair/9f3ka7x2q8"
# EMQX first: it is the broker that reliably answers from the VM.
# Reading every broker serially was the main realtime lag (~20s/run).
BROKERS = [("broker.emqx.io", 8084, "/mqtt"),
           ("broker.hivemq.com", 8884, "/mqtt"),
           ("test.mosquitto.org", 8081, "/mqtt")]

def _rl(n):
    out = b""
    while True:
        d = n % 128; n //= 128
        out += bytes([d | (0x80 if n else 0)])
        if not n: return out

def _str(s):
    b = s.encode(); return struct.pack(">H", len(b)) + b

def atomic_json(path, data, indent=None):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=indent)
    os.replace(tmp, path)

def _packet(ptype, payload):
    return bytes([ptype]) + _rl(len(payload)) + payload

class WS:
    def __init__(self, host, port, path):
        proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        if proxy:
            p = urlparse(proxy)
            sock = socket.create_connection((p.hostname, p.port or 3128), timeout=10)
            auth = ""
            if p.username:
                cred = base64.b64encode(f"{unquote(p.username)}:{unquote(p.password or '')}".encode()).decode()
                auth = f"Proxy-Authorization: Basic {cred}\r\n"
            sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth}\r\n".encode())
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = sock.recv(4096)
                if not chunk: raise IOError("proxy closed")
                resp += chunk
            if b" 200" not in resp.split(b"\r\n")[0]:
                raise IOError("proxy CONNECT failed: " + resp.split(b"\r\n")[0].decode(errors="replace"))
            self.buf = resp.split(b"\r\n\r\n", 1)[1]
        else:
            sock = socket.create_connection((host, port), timeout=10)
            self.buf = b""
        ctx = ssl.create_default_context()
        self.sock = ctx.wrap_socket(sock, server_hostname=host)
        self.sock.settimeout(10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                           "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           "Sec-WebSocket-Protocol: mqtt\r\n\r\n").encode())
        resp = self.buf
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk: raise IOError("ws closed")
            resp += chunk
        if b" 101" not in resp.split(b"\r\n")[0]:
            raise IOError("ws upgrade failed: " + resp.split(b"\r\n")[0].decode(errors="replace"))
        self.buf = resp.split(b"\r\n\r\n", 1)[1]

    def send(self, data):
        mask = os.urandom(4)
        n = len(data)
        hdr = bytearray([0x82])
        if n < 126: hdr.append(0x80 | n)
        elif n < 65536: hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
        else: hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
        hdr += mask
        self.sock.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk: raise IOError("ws closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self):
        payload = b""
        while True:
            h = self._read(2)
            fin, op = h[0] & 0x80, h[0] & 0x0F
            n = h[1] & 0x7F
            if n == 126: n = struct.unpack(">H", self._read(2))[0]
            elif n == 127: n = struct.unpack(">Q", self._read(8))[0]
            data = self._read(n)
            if op == 9:  # ping -> pong
                mask = os.urandom(4)
                self.sock.sendall(bytes([0x8A, 0x80 | len(data)]) + mask +
                                  bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
                continue
            payload += data
            if fin: return payload

def _connect(ws):
    cid = "gs-" + hashlib.md5(str(time.time()).encode()).hexdigest()[:10]
    ws.send(_packet(0x10, _str("MQTT") + bytes([4, 0x02]) + struct.pack(">H", 30) + _str(cid)))
    pkt = ws.recv()
    if not pkt or pkt[0] >> 4 != 2 or pkt[-1] != 0:
        raise IOError("MQTT CONNACK failed")

def publish(value, topic=TOPIC):
    if ":" not in value:
        value = f"{value}:{int(time.time())}"
    ok, last = [], None
    for host, port, path in BROKERS:
        try:
            ws = WS(host, port, path); _connect(ws)
            ws.send(_packet(0x31, _str(topic) + value.encode()))  # QoS0 retained
            time.sleep(0.5)
            ws.send(_packet(0xE0, b""))
            ok.append(host)
        except Exception as e:
            last = e
    if ok:
        return ",".join(ok)
    raise IOError(f"publish failed: {last}")

# Persistent dashboard publisher (22 Dec 2026, Junes: "pastikan tidak
# ada delay"): opening a fresh proxy+TLS+WS+MQTT connection for every
# snapshot added 1-3.6s to each adapter cycle, so the web lagged MT5
# by a full cycle. Reuse ONE connection; reconnect only on failure.
_PUB = {"ws": None, "host": None, "last_ping": 0.0, "buf": b""}
_PUB_LOCK = threading.Lock()

def _pub_drop():
    try:
        _PUB["ws"].sock.close()
    except Exception:
        pass
    _PUB.update(ws=None, host=None, buf=b"")

def _publish_json_once(ws, data, topic):
    # QoS1 retained + PUBACK: QoS0 + immediate disconnect could lose
    # the retained dashboard payload, leaving a fresh page with
    # minutes-old balance/equity (22 Dec 2026).
    pid = 1 + int(time.time() * 1000) % 60000
    ws.send(_packet(0x33, _str(topic) + struct.pack(">H", pid) + data))
    ws.sock.settimeout(3)
    deadline = time.time() + 3
    buf = _PUB["buf"]
    while time.time() < deadline:
        buf += ws.recv()
        while len(buf) >= 2:
            mult, rl, i = 1, 0, 1
            while i < len(buf):
                rl += (buf[i] & 0x7F) * mult; mult *= 128; i += 1
                if not buf[i-1] & 0x80: break
            if len(buf) < i + rl: break
            pkt, buf = buf[:i+rl], buf[i+rl:]
            if pkt[0] >> 4 == 4 and len(pkt) >= i + 2 and \
                    struct.unpack(">H", pkt[i:i+2])[0] == pid:
                _PUB["buf"] = buf
                return
    _PUB["buf"] = buf
    raise IOError("dashboard publish PUBACK timeout")

def publish_json(payload, topic=DASH_TOPIC):
    """Retained JSON publish over a persistent connection (dashboard
    stream). Returns broker host; raises if every broker fails."""
    data = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    if isinstance(data, str):
        data = data.encode()
    last = None
    with _PUB_LOCK:
        for host, port, path in BROKERS[:2]:
            for attempt in (1, 2):
                try:
                    if _PUB["ws"] is None or _PUB["host"] != host:
                        _pub_drop()
                        ws = WS(host, port, path); _connect(ws)
                        _PUB.update(ws=ws, host=host,
                                    last_ping=time.time(), buf=b"")
                    if time.time() - _PUB["last_ping"] > 20:
                        _PUB["ws"].send(_packet(0xC0, b""))  # PINGREQ
                        _PUB["last_ping"] = time.time()
                    _publish_json_once(_PUB["ws"], data, topic)
                    _PUB["last_ping"] = time.time()
                    return host
                except Exception as e:
                    last = e
                    _pub_drop()
                    if attempt == 2:
                        break
    raise IOError(f"publish_json failed: {last}")

def _read_one(broker, topic, wait):
    host, port, path = broker
    found = []
    if True:
        try:
            ws = WS(host, port, path); _connect(ws)
            ws.send(_packet(0x82, struct.pack(">H", 1) + _str(topic) + b"\x00"))
            ws.sock.settimeout(wait)
            deadline = time.time() + wait
            buf = b""
            while time.time() < deadline:
                try: buf += ws.recv()
                except Exception: break
                # parse MQTT packets in buf
                while len(buf) >= 2:
                    mult, rl, i = 1, 0, 1
                    while i < len(buf):
                        rl += (buf[i] & 0x7F) * mult; mult *= 128; i += 1
                        if not buf[i-1] & 0x80: break
                    if len(buf) < i + rl: break
                    pkt, buf = buf[:i+rl], buf[i+rl:]
                    if pkt[0] >> 4 == 3:
                        body = pkt[i:]
                        tlen = struct.unpack(">H", body[:2])[0]
                        found.append((body[2+tlen:].decode(errors="replace"), host))
                        return found
        except Exception:
            pass
    return found

def read(topic=TOPIC, wait=2, fallback=True):
    """EMQX first (only broker reachable from the VM; the others burn a
    10s connect timeout each and were the realtime lag). Fallback to
    the rest in parallel only if EMQX has nothing."""
    found = _read_one(BROKERS[0], topic, wait)
    if not found and fallback:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(BROKERS) - 1) as ex:
            for part in ex.map(lambda b: _read_one(b, topic, wait), BROKERS[1:]):
                found += part
    if found:
        def ts_of(v):
            try: return int(v.split(":", 1)[1])
            except Exception: return 0
        return max(found, key=lambda x: ts_of(x[0]))
    return None, BROKERS[0][0]

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "read"
    if cmd == "publish":
        print("published via", publish(sys.argv[2]))
    elif cmd == "sync":
        # Lot setting in parallel with control (dashboard SET LOT).
        from concurrent.futures import ThreadPoolExecutor as _TPE
        def _lot_sync():
            try:
                v, _h = read(LOT_TOPIC, wait=1, fallback=False)
                parts = (v or "").split(":")
                lot = round(float(parts[0]), 2)
                ts = int(parts[1]) if len(parts) > 1 else 0
                if 0.01 <= lot <= 1.00:
                    lp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lot.json")
                    cur = {}
                    try: cur = json.load(open(lp))
                    except Exception: pass
                    if ts >= int(cur.get("ts") or 0):
                        atomic_json(lp, {"lot": lot, "ts": ts})
            except Exception:
                pass
        def _pair_sync():
            try:
                v, _h = read(PAIR_TOPIC, wait=1, fallback=False)
                parts = (v or "").split(":")
                if parts[0] in ("xau", "btc", "both"):
                    ts = int(parts[1]) if len(parts) > 1 else 0
                    pp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pair.json")
                    cur = {}
                    try: cur = json.load(open(pp))
                    except Exception: pass
                    if ts >= int(cur.get("ts") or 0):
                        atomic_json(pp, {"pair": parts[0], "ts": ts})
            except Exception:
                pass
        _pair_thread = _TPE(max_workers=1).submit(_pair_sync)
        _lot_thread = _TPE(max_workers=1).submit(_lot_sync)
        # Apply retained control to control.json; print result JSON.
        here = os.path.dirname(os.path.abspath(__file__))
        cpath = os.path.join(here, "control.json")
        try:
            val, host = read(wait=1, fallback=False)
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)})); sys.exit(0)
        raw_val = val or ""
        val = raw_val.split(":", 1)[0]
        try: retained_ts = int(raw_val.split(":", 1)[1])
        except Exception: retained_ts = 0
        if retained_ts > int(time.time()) + 300:
            print(json.dumps({"ok": False, "error": "control ts in future, ignored"}))
            try: _lot_thread.result(timeout=8); _pair_thread.result(timeout=8)
            except Exception: pass
            sys.exit(0)
        if val in ("start", "stop"):
            enabled = val == "start"
            cur = {}
            try: cur = json.load(open(cpath))
            except Exception: pass
            if retained_ts and int(cur.get("ts") or 0) > retained_ts:
                print(json.dumps({"ok": True, "value": val, "broker": host,
                                  "note": "stale retained ignored, newer control kept"}))
                try: _lot_thread.result(timeout=8); _pair_thread.result(timeout=8)
                except Exception: pass
                sys.exit(0)
            # Always advance ts, even when enabled is unchanged: otherwise
            # an older opposite retained command from another broker can
            # pass the guard later and flip START/STOP back.
            atomic_json(cpath, {"enabled": enabled,
                                "updated_by": "dashboard-mqtt",
                                "broker": host,
                                "ts": max(retained_ts, int(time.time()))},
                        indent=2)
            print(json.dumps({"ok": True, "value": val, "broker": host}))
        else:
            print(json.dumps({"ok": True, "value": val, "broker": host, "note": "no retained control"}))
        try: _lot_thread.result(timeout=8); _pair_thread.result(timeout=8)
        except Exception: pass
    else:
        print(read())
