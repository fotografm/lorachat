#!/usr/bin/env python3
"""lorachatd - always-on service for a Heltec V3 running the LoRa_SimpleChat firmware.

- Owns the Heltec's serial port and switches on the firmware's machine side
  channel (APC strings), so every frame is seen even when nobody is connected.
- Logs every frame, one JSON line per event, to DATA/log/YYYY-MM-DD.jsonl.
- Positions sent as "!pos LAT,LON a<alt m> s<sats> v<km/h>" go to
  DATA/gpx/YYYY-MM-DD_<nick>.gpx (one GPX track per sender per day).
- Offers a virtual serial port (RUN/tty) so picocom ("lorachat") still shows
  the Heltec's own terminal screen, with the side channel removed.
- Web: landing page (:80), live map (:8081), browser chat (:8082).

Copyright (c) 2026 fotografm. MIT License, see LICENSE.
"""

import asyncio
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import termios
import time
import tty

import serial
from aiohttp import WSMsgType, web

PORT = os.environ.get("LORACHAT_PORT", "/dev/ttyUSB0")
DATA = os.environ.get("LORACHAT_DATA", "/var/lib/lorachat")
RUN = os.environ.get("LORACHAT_RUN", "/run/lorachat")
WEB = os.environ.get("LORACHAT_WEB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "web"))
HOST = os.environ.get("LORACHAT_HOST") or socket.gethostname().split("-")[0]
LANDING_PORT = int(os.environ.get("LORACHAT_LANDING_PORT", "80"))
MAP_PORT = int(os.environ.get("LORACHAT_MAP_PORT", "8081"))
CHAT_PORT = int(os.environ.get("LORACHAT_CHAT_PORT", "8082"))
HISTORY = 400            # events sent to a new chat page

# Long-TX test: a Cardputer asks for a burst to align its antenna. Hidden frame:
#   v2: "LTX" 0x02 + u32 time + u8 seconds (5-30) + 8 byte code  (17 bytes)
#   v1: "LTX" 0x01 + u32 time + 8 byte code = 5 s                 (16 bytes)
# code = HMAC-SHA256(shared secret, everything before it)[:8].
LONGTX_KEY = os.environ.get("LORACHAT_LONGTX_KEY", "/etc/lorachat/longtx.key")
LONGTX_WINDOW = int(os.environ.get("LORACHAT_LONGTX_WINDOW", "7200"))   # s, Cardputer clock may drift
LONGTX_SYMBOL_S = 0.032768   # one SF12/125 kHz symbol; the burst = this many preamble symbols
LONGTX_GAP = 20          # s, at least this long after the end of a burst
LONGTX_DUTY_MAX_MS = 288000   # no burst when more than 8 % of the hour is already used

MAX_NICK, MAX_MSG, MAX_REPLY_MSG = 10, 116, 107

log = logging.getLogger("lorachatd")

# ------------------------------------------------------------------ protocol


def fnv1a(b: bytes) -> int:
    v = 2166136261
    for c in b:
        v ^= c
        v = (v * 16777619) & 0xFFFFFFFF
    return v


def decode(frame: bytes):
    """Return (nick or None, text bytes, reply id 'XXXXXXXX' or None), as the M5 app decodes."""
    if frame:
        m = frame[0]
        nl = m & 0x7F
        if m & 0x80 and 0 < nl <= MAX_NICK and len(frame) > 1 + nl:
            nick = frame[1:1 + nl]
            if all(0x20 <= c <= 0x7E for c in nick):
                body = frame[1 + nl:]
                reply = None
                if len(body) > 9 and body[0] == 0x1D and all(c in b"0123456789ABCDEF" for c in body[1:9]):
                    reply = body[1:9].decode()
                    body = body[9:]
                return nick.decode(), body, reply
    return None, frame, None


def clean(b: bytes) -> str:
    """Text for display: UTF-8 with control characters replaced."""
    s = b.decode("utf-8", "replace")
    return "".join(ch if ch >= " " and not ("\x7f" <= ch <= "\x9f") else "?" for ch in s)


POS_RE = re.compile(r"^!pos\s+(-?\d{1,2}(?:\.\d+)?),\s*(-?\d{1,3}(?:\.\d+)?)((?:\s+[a-z]-?\d+(?:\.\d+)?)*)\s*$")


def parse_pos(text: str):
    m = POS_RE.match(text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    pos = {"lat": lat, "lon": lon}
    for tok in m.group(3).split():
        key = {"a": "alt", "s": "sats", "v": "kmh"}.get(tok[0])
        if key:
            val = float(tok[1:])
            pos[key] = int(val) if key == "sats" or val.is_integer() else val
    return pos


# ------------------------------------------------------------------ storage


def today() -> str:
    return datetime.date.today().isoformat()


def log_path(day: str) -> str:
    return os.path.join(DATA, "log", day + ".jsonl")


def append_event(ev: dict):
    os.makedirs(os.path.join(DATA, "log"), exist_ok=True)
    with open(log_path(ev["date"]), "a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def read_day(day: str):
    out = []
    try:
        with open(log_path(day)) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except FileNotFoundError:
        pass
    return out


def log_days():
    try:
        return sorted(n[:-6] for n in os.listdir(os.path.join(DATA, "log")) if n.endswith(".jsonl"))
    except FileNotFoundError:
        return []


def recent_events(n: int):
    out = []
    for day in reversed(log_days()):
        out = read_day(day) + out
        if len(out) >= n:
            break
    return out[-n:]


def safe_name(nick: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", nick) or "_"


def write_gpx(day: str, nick: str):
    pts = [e for e in read_day(day) if e.get("pos") and e.get("nick") == nick]
    os.makedirs(os.path.join(DATA, "gpx"), exist_ok=True)
    name = f"{nick} {day}".replace("&", "&amp;").replace("<", "&lt;")
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="lorachatd" xmlns="http://www.topografix.com/GPX/1/1">',
             f"<metadata><name>{name}</name></metadata>",
             f"<trk><name>{name}</name><trkseg>"]
    for e in pts:
        p = e["pos"]
        t = datetime.datetime.fromtimestamp(e["ts"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        inner = ""
        if "alt" in p:
            inner += f"<ele>{p['alt']}</ele>"
        inner += f"<time>{t}</time>"
        if "sats" in p:
            inner += f"<sat>{p['sats']}</sat>"
        lines.append(f'<trkpt lat="{p["lat"]:.6f}" lon="{p["lon"]:.6f}">{inner}</trkpt>')
    lines += ["</trkseg></trk>", "</gpx>", ""]
    path = os.path.join(DATA, "gpx", f"{day}_{safe_name(nick)}.gpx")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines))
    os.replace(tmp, path)


# ------------------------------------------------------------------ the service


class Service:
    def __init__(self):
        self.ser = None
        self.buf = b""
        self.state = {"nick": "", "power": None, "duty_ms": 0, "rx": 0, "tx": 0, "bad": 0,
                      "uptime": 0, "link": False, "freq": "869.525", "sf": 12, "bw": 125}
        self.last_rssi = None
        self.last_snr = None
        self.clients = set()
        self.ids = {}                       # reply id -> (nick, text), recent messages
        self.loop = None
        self.pty_master = self.pty_slave = None
        self.pty_name = None
        self.pty_in_use = False
        self.capture = None                     # screen output of a command from the web chat
        self.meter_ws = set()                   # chat pages with the live signal meter open
        self.longtx_used = {}                   # request times already served (no replays)
        self.longtx_last = 0.0
        self.longtx_last_dur = 0
        for e in recent_events(2000):
            self.remember(e)

    # ---- helpers
    def remember(self, e):
        if e.get("id") and e.get("kind") in ("rx", "tx"):
            self.ids[e["id"]] = (e.get("nick", ""), e.get("text", ""))
            if len(self.ids) > 3000:
                for k in list(self.ids)[:1000]:
                    del self.ids[k]

    def broadcast(self, msg: dict):
        data = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients):
            asyncio.ensure_future(self._send(ws, data))

    async def _send(self, ws, data):
        try:
            await ws.send_str(data)
        except Exception:
            self.clients.discard(ws)

    async def _send_meter(self, ws, data):
        try:
            await ws.send_str(data)
        except Exception:
            self.meter_off(ws)

    def meter_on(self, ws):
        first = not self.meter_ws
        self.meter_ws.add(ws)
        if first:
            self.osc("lc;M=1")

    def meter_off(self, ws):
        if ws in self.meter_ws:
            self.meter_ws.discard(ws)
            if not self.meter_ws:
                self.osc("lc;M=0")

    async def meter_task(self):
        """Renew the firmware's 10 s meter lease while any page shows the meter."""
        while True:
            await asyncio.sleep(3)
            if self.meter_ws:
                self.osc("lc;M=1")

    def osc(self, s: str):
        if self.ser:
            try:
                self.ser.write(b"\x1b]" + s.encode() + b"\x07")
            except Exception as ex:
                log.warning("serial write failed: %s", ex)
                self.close_serial()

    def send_clock(self):
        self.osc("lc;T=" + time.strftime("%H:%M:%S"))

    # ---- virtual serial port for picocom
    def setup_pty(self):
        os.makedirs(RUN, exist_ok=True)
        self.pty_master, self.pty_slave = os.openpty()
        tty.setraw(self.pty_slave)                 # no echo back into the Heltec
        os.set_blocking(self.pty_master, False)
        self.pty_name = os.ttyname(self.pty_slave)
        link = os.path.join(RUN, "tty")
        try:
            os.unlink(link)
        except FileNotFoundError:
            pass
        os.symlink(self.pty_name, link)
        self.loop.add_reader(self.pty_master, self.on_pty)
        log.info("virtual serial port %s -> %s", link, self.pty_name)

    def on_pty(self):
        try:
            data = os.read(self.pty_master, 4096)
        except (BlockingIOError, OSError):
            return
        if data and self.ser:
            try:
                self.ser.write(data)
            except Exception as ex:
                log.warning("serial write failed: %s", ex)
                self.close_serial()

    def to_pty(self, data: bytes):
        try:
            os.write(self.pty_master, data)
        except (BlockingIOError, OSError):
            pass                                   # nobody reading: drop

    async def watch_pty(self):
        """Throw away queued screen output while no picocom has the port open,
        so a new picocom does not first get minutes of stale output."""
        while True:
            used = False
            try:
                for pid in os.listdir("/proc"):
                    if not pid.isdigit() or int(pid) == os.getpid():
                        continue
                    fd_dir = f"/proc/{pid}/fd"
                    try:
                        for fd in os.listdir(fd_dir):
                            if os.readlink(f"{fd_dir}/{fd}") == self.pty_name:
                                used = True
                                break
                    except OSError:
                        continue
                    if used:
                        break
            except OSError:
                pass
            if not used:
                try:
                    termios.tcflush(self.pty_slave, termios.TCIFLUSH)
                except termios.error:
                    pass
            self.pty_in_use = used
            await asyncio.sleep(2)

    # ---- serial link to the Heltec
    def close_serial(self):
        if self.ser:
            try:
                self.loop.remove_reader(self.ser.fileno())
            except Exception:
                pass
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        if self.state["link"]:
            self.state["link"] = False
            self.broadcast({"type": "state", "state": self.state})
            log.warning("Heltec disconnected")

    async def serial_task(self):
        while True:
            if not self.ser:
                try:
                    s = serial.Serial()
                    s.port = PORT
                    s.baudrate = 115200
                    s.timeout = 0
                    s.open()
                    self.ser = s
                    self.buf = b""
                    self.loop.add_reader(s.fileno(), self.on_serial)
                    self.state["link"] = True
                    self.state["uptime"] = 0           # re-send the clock on the first HI
                    log.info("opened %s", PORT)
                    self.osc("lc;X=1")
                    self.broadcast({"type": "state", "state": self.state})
                except Exception as ex:
                    log.debug("open %s failed: %s", PORT, ex)
                    self.ser = None
            else:
                self.osc("lc;X=1")                     # survives a Heltec reboot
            await asyncio.sleep(30 if self.ser else 5)

    def on_serial(self):
        try:
            data = self.ser.read(4096)
        except Exception as ex:
            log.warning("serial read failed: %s", ex)
            self.close_serial()
            return
        if data:
            self.feed(data)

    def feed(self, data: bytes):
        self.buf += data
        out = bytearray()
        while True:
            i = self.buf.find(b"\x1b_")
            if i < 0:
                if self.buf.endswith(b"\x1b"):        # maybe the start of an APC
                    out += self.buf[:-1]
                    self.buf = b"\x1b"
                else:
                    out += self.buf
                    self.buf = b""
                break
            out += self.buf[:i]
            j = self.buf.find(b"\x1b\\", i + 2)
            if j < 0:
                if len(self.buf) - i > 4000:          # never closed: give up on it
                    out += self.buf[i:]
                    self.buf = b""
                else:
                    self.buf = self.buf[i:]
                break
            if self.buf[i + 2:j] == b"lcx;EXIT":
                out += self.buf[i:j + 2]                # for the lorachat terminal program
            try:
                self.apc(self.buf[i + 2:j].decode("ascii", "replace"))
            except Exception:
                log.exception("bad side-channel message")
            self.buf = self.buf[j + 2:]
        if out:
            if self.capture is not None:
                self.capture += out
            self.to_pty(bytes(out))

    # ---- side-channel messages from the firmware
    def apc(self, body: str):
        f = body.split(";")
        if len(f) < 2 or f[0] != "lcx":
            return
        kind = f[1]
        if kind == "M" and len(f) >= 4:         # live meter sample: straight to the pages, no logging
            if self.meter_ws:
                data = '{"type":"m","v":%s,"ms":%s}' % (float(f[2]), int(f[3]))
                for ws in list(self.meter_ws):
                    asyncio.ensure_future(self._send_meter(ws, data))
            return
        now = time.time()
        base = {"ts": round(now, 1), "date": today(), "time": time.strftime("%H:%M:%S", time.localtime(now))}
        if kind == "HI" and len(f) >= 9:
            up = int(f[8])
            first = up < self.state["uptime"] or self.state["uptime"] == 0
            self.state.update(nick=f[2], power=int(f[3]), duty_ms=int(f[4]), rx=int(f[5]),
                              tx=int(f[6]), bad=int(f[7]), uptime=up, link=True)
            if first:
                self.send_clock()
            self.broadcast({"type": "state", "state": self.state})
        elif kind == "ST" and len(f) >= 3:
            try:
                text = bytes.fromhex(f[2]).decode("utf-8", "replace")
            except ValueError:
                return
            self.broadcast({"type": "status", "text": text})
        elif kind in ("RX", "TX"):
            if kind == "RX" and len(f) >= 5:
                rssi, snr, hx = float(f[2]), float(f[3]), f[4]
                ev = dict(base, kind="rx", rssi=rssi, snr=snr)
                self.last_rssi, self.last_snr = rssi, snr
                self.state["rx"] += 1
            elif kind == "TX" and len(f) >= 4:
                hx = f[3]
                ev = dict(base, kind="tx", air_ms=int(f[2]))
                self.state["tx"] += 1
            else:
                return
            try:
                frame = bytes.fromhex(hx)
            except ValueError:
                return
            if kind == "RX" and ((len(frame) == 16 and frame[:4] == b"LTX\x01") or
                                 (len(frame) == 17 and frame[:4] == b"LTX\x02")):
                self.longtx_request(frame, ev, now)
                return
            if kind == "TX" and frame[:4] == b"LTXR":
                ev.update(kind="longtx", what="burst", nick=self.state.get("nick", ""))
                self.record(ev)
                return
            nick, body, reply = decode(frame)
            ev["text"] = clean(body)
            if nick is None:
                ev["nick"] = "?"
                ev["raw"] = hx
            else:
                ev["nick"] = nick
                ev["id"] = "%08X" % fnv1a(body)
                if reply:
                    ev["reply"] = reply
                    if reply in self.ids:
                        ev["reply_to"] = {"nick": self.ids[reply][0], "text": self.ids[reply][1]}
                pos = parse_pos(ev["text"])
                if pos:
                    ev["pos"] = pos
            self.record(ev)
        elif kind == "BAD" and len(f) >= 5:
            ev = dict(base, kind="bad", what=f[2], rssi=float(f[3]) if f[3] else None, len=int(f[4] or 0))
            self.state["bad"] += 1
            self.record(ev)

    # ---- long-TX test burst for a Cardputer
    def longtx_key(self):
        try:
            with open(LONGTX_KEY) as f:
                return bytes.fromhex(f.read().strip())
        except (OSError, ValueError):
            return None

    def longtx_request(self, frame, ev, now):
        """Check a long-TX request and, if it is good, have the Heltec send the burst."""
        ts = int.from_bytes(frame[4:8], "big")
        n = 8 if frame[3] == 1 else 9                  # signed part
        dur = 5 if frame[3] == 1 else frame[8]
        ev.update(kind="longtx", what="request", skew=int(ts - now), dur=dur)   # skew: sender clock minus ours
        key = self.longtx_key()
        why = None
        if not key:
            why = "no key on this station (%s)" % LONGTX_KEY
        elif not hmac.compare_digest(hmac.new(key, frame[:n], hashlib.sha256).digest()[:8], frame[n:n + 8]):
            why = "wrong code"
        elif not 5 <= dur <= 30:
            why = "length %d s not allowed (5-30)" % dur
        elif abs(now - ts) > LONGTX_WINDOW:
            why = "sender clock off by %d min" % round((ts - now) / 60)
        elif ts in self.longtx_used:
            why = "repeated request"
        elif now - self.longtx_last < self.longtx_last_dur + LONGTX_GAP:
            why = "too soon, wait %d s" % (self.longtx_last_dur + LONGTX_GAP - (now - self.longtx_last) + 1)
        elif self.state.get("duty_ms", 0) + dur * 1000 > LONGTX_DUTY_MAX_MS:
            why = "duty cycle: would pass 8 % of the hour"
        elif not self.ser:
            why = "Heltec not connected"
        if why:
            ev.update(ok=False, result=why)
            log.info("long TX request refused: %s", why)
        else:
            self.longtx_used = {t: v for t, v in self.longtx_used.items() if now - v < 2 * LONGTX_WINDOW}
            self.longtx_used[ts] = now
            self.longtx_last = now
            self.longtx_last_dur = dur
            burst = b"LTXR" + (self.state.get("nick") or HOST).encode("ascii", "replace")[:10]
            self.osc("lc;L=%d;%s" % (round(dur / LONGTX_SYMBOL_S), burst.hex()))
            ev.update(ok=True, result="burst queued")
            log.info("long TX request accepted (clock skew %d s)", ev["skew"])
        self.record(ev)

    def record(self, ev):
        append_event(ev)
        self.remember(ev)
        if ev.get("pos"):
            try:
                write_gpx(ev["date"], ev["nick"])
            except Exception:
                log.exception("GPX write failed")
        self.broadcast({"type": "event", "event": ev})
        self.broadcast({"type": "state", "state": self.state})

    # ---- web: chat
    async def chat_ws(self, request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self.clients.add(ws)
        history = [] if request.query.get("history") == "0" else recent_events(HISTORY)
        await ws.send_str(json.dumps({"type": "hello", "host": HOST, "state": self.state,
                                      "page": page_version("chat.html"), "history": history}, ensure_ascii=False))
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except ValueError:
                continue
            if m.get("type") == "send":
                err = self.send_from_web(str(m.get("text", "")), m.get("reply"), ws)
                if err:
                    await ws.send_str(json.dumps({"type": "status", "text": err}))
            elif m.get("type") == "meter":
                if m.get("on"):
                    self.meter_on(ws)
                else:
                    self.meter_off(ws)
        self.clients.discard(ws)
        self.meter_off(ws)
        return ws

    def send_from_web(self, text, reply, ws=None):
        text = text.strip()
        if not text:
            return "Nothing to send"
        if not all(" " <= c <= "~" for c in text):
            return "Only plain ASCII characters can be sent (no umlauts or emoji)"
        if text.startswith("/"):
            return self.command_from_web(text, ws)
        if reply is not None and not re.fullmatch(r"[0-9A-F]{8}", str(reply)):
            return "Bad reply reference"
        limit = MAX_REPLY_MSG if reply else MAX_MSG
        if len(text) > limit:
            return f"Too long: {len(text)}/{limit}"
        if not self.ser:
            return "Heltec not connected"
        self.osc(f"lc;S={reply or '-'};{text.encode().hex()}")
        return None

    def command_from_web(self, text, ws):
        """A line starting with / is a firmware command (/power, /nick, /cca, ...).
        It is typed into the firmware as keystrokes, exactly as in the terminal;
        Ctrl+U first clears the typing line (a half-typed line in a lorachat
        terminal is lost). The firmware's reply lines are captured for 2 s and
        sent back to the web client that asked."""
        cmd = text.split()[0].lower()
        if cmd in ("/exit", "/quit"):
            return f"{cmd} only works in the lorachat terminal"
        if len(text) > 200:
            return "Command too long"
        if not self.ser:
            return "Heltec not connected"
        if self.capture is not None:
            return "Previous command still running, try again in a moment"
        log.info("command from the web chat: %s", text)
        self.capture = bytearray()
        try:
            self.ser.write(b"\x15" + text.encode() + b"\r")
        except Exception as ex:
            self.capture = None
            log.warning("serial write failed: %s", ex)
            self.close_serial()
            return "Heltec not connected"
        asyncio.ensure_future(self._command_reply(text, ws))
        return None

    async def _command_reply(self, text, ws):
        await asyncio.sleep(2.0)
        raw = bytes(self.capture or b"").decode("utf-8", "replace")
        self.capture = None
        raw = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[78]", "\n", raw)
        lines = []
        for ln in re.split(r"[\r\n]+", raw):
            # firmware info lines are indented by 4 spaces; skip RX signal / reply sub-lines
            if not ln.startswith("    ") or not ln.strip():
                continue
            t = ln.strip()
            if re.match(r"-?\d+ dBm  SNR", t) or t.startswith("re #") or t.startswith("re ?"):
                continue
            if lines and t[0].islower():           # the firmware wrapped a long line
                lines[-1] += " " + t
            elif t not in lines:
                lines.append(t)
        if ws is not None:
            await self._send(ws, json.dumps({"type": "cmd", "command": text, "lines": lines}, ensure_ascii=False))

    # ---- web: map
    async def api_days(self, request):
        days = sorted({n[:10] for n in os.listdir(os.path.join(DATA, "gpx"))} if os.path.isdir(os.path.join(DATA, "gpx")) else set())
        if today() not in days:
            days.append(today())
        return web.json_response({"days": days, "today": today()})

    async def api_positions(self, request):
        day = request.query.get("day", today())
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise web.HTTPBadRequest()
        tracks = {}
        for e in read_day(day):
            if e.get("pos"):
                p = e["pos"]
                tracks.setdefault(e["nick"], []).append(
                    {"ts": e["ts"], "time": e["time"], "lat": p["lat"], "lon": p["lon"], "alt": p.get("alt"),
                     "sats": p.get("sats"), "kmh": p.get("kmh"), "rssi": e.get("rssi"), "snr": e.get("snr"),
                     "kind": e["kind"]})
        gpx = []
        gdir = os.path.join(DATA, "gpx")
        if os.path.isdir(gdir):
            gpx = sorted(n for n in os.listdir(gdir) if n.startswith(day) and n.endswith(".gpx"))
        return web.json_response({"day": day, "tracks": tracks, "gpx": gpx})

    async def api_delete_track(self, request):
        """Delete one day's tracks: every position message of that day leaves the
        log (chat messages stay) and the day's GPX files are removed. JSON POST
        only, so a plain cross-site form can't trigger it."""
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        body = await request.json()
        day = str(body.get("day", ""))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise web.HTTPBadRequest()
        removed = 0
        path = log_path(day)
        if os.path.isfile(path):
            keep = []
            with open(path) as f:
                for line in f:
                    try:
                        if json.loads(line).get("pos"):
                            removed += 1
                            continue
                    except ValueError:
                        pass
                    keep.append(line)
            with open(path + ".tmp", "w") as f:
                f.writelines(keep)
            os.replace(path + ".tmp", path)
        gdir = os.path.join(DATA, "gpx")
        files = 0
        if os.path.isdir(gdir):
            for n in os.listdir(gdir):
                if n.startswith(day + "_") and n.endswith(".gpx"):
                    os.remove(os.path.join(gdir, n))
                    files += 1
        log.info("deleted track %s: %d positions, %d GPX files", day, removed, files)
        return web.json_response({"day": day, "positions": removed, "gpx_files": files})

    async def gpx_file(self, request):
        name = request.match_info["name"]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_[A-Za-z0-9_-]+\.gpx", name):
            raise web.HTTPNotFound()
        path = os.path.join(DATA, "gpx", name)
        if not os.path.isfile(path):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": "application/gpx+xml",
                                               "Content-Disposition": f'attachment; filename="{name}"'})


# ------------------------------------------------------------------ web apps


def page_version(name):
    """Fingerprint of a page file as it is on disk now. The chat page carries the
    one it was served with and reloads itself when the service reports another."""
    try:
        with open(os.path.join(WEB, name), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:12]
    except OSError:
        return ""


def page(name):
    async def handler(request):
        with open(os.path.join(WEB, name), encoding="utf-8") as f:
            text = f.read().replace("{{HOST}}", HOST).replace("{{CHAT_PORT}}", str(CHAT_PORT)) \
                           .replace("{{MAP_PORT}}", str(MAP_PORT)).replace("{{PAGE_VER}}", page_version(name))
        # no-store: browsers (Android Chrome) must not show a kept copy of an old version
        return web.Response(text=text, content_type="text/html", headers={"Cache-Control": "no-store"})
    return handler


async def textsize(request):
    return web.FileResponse(os.path.join(WEB, "textsize.js"), headers={"Cache-Control": "no-cache"})


async def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    svc = Service()
    svc.loop = asyncio.get_running_loop()
    svc.setup_pty()

    landing = web.Application()
    landing.router.add_get("/", page("landing.html"))
    landing.router.add_get("/textsize.js", textsize)

    chat = web.Application()
    chat.router.add_get("/", page("chat.html"))
    chat.router.add_get("/ws", svc.chat_ws)
    chat.router.add_get("/textsize.js", textsize)

    mapapp = web.Application()
    mapapp.router.add_get("/", page("map.html"))
    mapapp.router.add_get("/api/days", svc.api_days)
    mapapp.router.add_get("/api/positions", svc.api_positions)
    mapapp.router.add_get("/gpx/{name}", svc.gpx_file)
    mapapp.router.add_post("/api/delete_track", svc.api_delete_track)
    mapapp.router.add_get("/textsize.js", textsize)

    for app, port in ((landing, LANDING_PORT), (chat, CHAT_PORT), (mapapp, MAP_PORT)):
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
        log.info("listening on :%d", port)

    await asyncio.gather(svc.serial_task(), svc.watch_pty(), svc.meter_task())


if __name__ == "__main__":
    asyncio.run(main())
