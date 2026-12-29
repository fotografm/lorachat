#!/usr/bin/env python3
"""lorachatd - always-on service for a Heltec V3 running the LoRa_SimpleChat firmware.

- Owns the Heltec's serial port and switches on the firmware's machine side
  channel (APC strings), so every frame is seen even when nobody is connected.
- Logs every frame, one JSON line per event, to DATA/log/YYYY-MM-DD.jsonl.
- Positions sent as "!pos LAT,LON a<alt m> s<sats> v<km/h>" go to
  DATA/gpx/YYYY-MM-DD_<nick>.gpx (one GPX track per sender per day).
- Offers a virtual serial port (RUN/tty) so picocom ("lorachat") still shows
  the Heltec's own terminal screen, with the side channel removed.
- Web: landing page (:80), live map (:8081), browser chat (:8082),
  signal log (:8083).

Copyright (c) 2026 fotografm. MIT License, see LICENSE.
"""

import asyncio
import datetime
import hashlib
import hmac
import json
import logging
import os
import random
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
RXLOG_PORT = int(os.environ.get("LORACHAT_RXLOG_PORT", "8083"))   # signal log page
HISTORY = 400            # events sent to a new chat page

# Long-TX test: a Cardputer asks for a burst to align its antenna. Hidden frame:
#   v2: "LTX" 0x02 + u32 time + u8 seconds (5-30) + 8 byte code  (17 bytes)
#   v1: "LTX" 0x01 + u32 time + 8 byte code = 5 s                 (16 bytes)
# code = HMAC-SHA256(shared secret, everything before it)[:8].
LONGTX_KEY = os.environ.get("LORACHAT_LONGTX_KEY", "/etc/lorachat/longtx.key")
LONGTX_WINDOW = int(os.environ.get("LORACHAT_LONGTX_WINDOW", "7200"))   # s, Cardputer clock may drift
LONGTX_GAP = 20          # s, at least this long after the end of a burst
LONGTX_DUTY_MAX_MS = 288000   # no burst when more than 8 % of the hour is already used
LONGTX_DEF = 5           # s, plain /longtx from the web chat; /longtx N = 5-30 s
LONGTX_LISTEN = 12       # s after the burst should have ended: "no burst heard"
DUTY_LIMIT_MS = 360000   # the firmware's own limit: 10 % of the hour

# Poke: "!poke" keep-alive / test frame, as the Cardputer sends it. /poke on|off|N
# from the web chat; the setting is kept in DATA/settings.json. Default off.
POKE_TEXT = "!poke"
POKE_DEFAULT = 300       # s, /poke on
POKE_MIN = 30            # shortest interval (about 5 % of the 10 % duty limit)
POKE_RETRY = 60          # s, try again when the poke did not go out

# Ping / pong: a chat message "/ping" heard from another node is answered
# with "!pong" after a random 1-4 s (several answering nodes then rarely
# collide). /pong on|off switches the answer, kept in settings.json, default on.
PING_TEXT = "/ping"
PONG_TEXT = "!pong"
PONG_DELAY = (1.0, 4.0) # s, random wait before the answer
PONG_GAP = 10           # s, at most one answer in this time


def is_ping(text):
    """True for "/ping" and for "/ping <anything>": the laptop server pads its pings
    with dots ("/ping ....") so that ping and answer are on air equally long."""
    t = text.strip().lower()
    return t == PING_TEXT or t.startswith(PING_TEXT + " ")


# Sending a reply keeps the radio busy for a couple of seconds. There is a cap
# on how much any radio may transmit each hour, so before answering a ping we
# check there is still room. 2500 is about 2.5 seconds - a safe over-estimate of
# how long one reply takes. (The radio also enforces the hourly cap itself.)
PONG_AIRTIME_MS = 2500

def symbol_s(sf):
    """Length of one LoRa symbol at 125 kHz, in seconds (SF12: 0.032768)."""
    return 2 ** sf / 125000


def pong_text(nick, rssi, snr):
    """Build the short reply we send when another radio "pings" us.

    Example:  !pong -101 2.25 balcony
    - the two numbers are how strongly (rssi) and how clearly (snr) we heard
      the ping - rssi first (whole dB, as the radio gives it), then snr
      exactly as measured (the radio gives it in 0.25 dB steps: 2.25, -9.5,
      -19.75; trailing zeros dropped, so -9.0 is sent as -9).
    - the name at the end is the radio that sent the ping.
    We do not repeat our own name - it already travels with the message.

    If we do not have the two numbers we just send a plain "!pong".
    """
    if rssi is None or snr is None:
        return PONG_TEXT
    # int(round(...)), not %.0f: %.0f prints "-0" for e.g. -0.4.
    snr_txt = ("%.2f" % snr).rstrip("0").rstrip(".")
    if snr_txt in ("-0", ""):
        snr_txt = "0"
    return "%s %d %s %s" % (PONG_TEXT, int(round(rssi)), snr_txt, nick)

SETTINGS = os.path.join(DATA, "settings.json")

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
                      "uptime": 0, "link": False, "freq": "869.525", "sf": 12, "bw": 125,
                      "rx_gain": None}         # boosted RX gain read from the chip: ON, OFF, ?; None = not reported
        self.last_rssi = None
        self.last_snr = None
        self.clients = set()
        self.ids = {}                       # reply id -> (nick, text), recent messages
        self.loop = None
        self.pty_master = self.pty_slave = None
        self.pty_name = None
        self.pty_in_use = False
        self.capture = None                     # screen output of a command from the web chat
        self.capture_status = ""                # last status line text during that command
        self.meter_ws = set()                   # chat pages with the live signal meter open
        self.longtx_used = {}                   # request times already served (no replays)
        self.longtx_last = 0.0
        self.longtx_last_dur = 0
        self.longtx_asked = None                # (time, seconds) of our own request to another station
        self.longtx_heard = False
        self.longtx_answer = True               # answer other stations' long-TX requests (/longtx answer)
        self.poke = 0                           # s between pokes, 0 = off
        self.next_poke = 0.0
        self.last_poke = ""                     # clock time of the last poke that went out
        self.pong = True                        # answer "/ping" with "!pong" (/pong on|off)
        self.pong_pending = False
        self.last_pong = 0.0
        self.load_settings()
        for e in recent_events(2000):
            self.remember(e)

    # ---- settings kept over restarts
    def load_settings(self):
        try:
            with open(SETTINGS) as f:
                st = json.load(f)
            p = int(st.get("poke", 0))
            self.poke = 0 if p <= 0 else max(POKE_MIN, min(3600, p))
            self.longtx_answer = bool(st.get("longtx_answer", True))
            self.pong = bool(st.get("pong", True))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self.state["longtx_answer"] = self.longtx_answer
        self.state["poke"] = self.poke
        self.state["pong"] = self.pong
        if self.poke:
            self.next_poke = time.time() + 30           # first poke shortly after start

    def save_settings(self):
        try:
            os.makedirs(DATA, exist_ok=True)
            with open(SETTINGS + ".tmp", "w") as f:
                json.dump({"poke": self.poke, "longtx_answer": self.longtx_answer,
                           "pong": self.pong}, f)
            os.replace(SETTINGS + ".tmp", SETTINGS)
        except OSError as ex:
            log.warning("could not save %s: %s", SETTINGS, ex)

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
            # firmware with /sf reports its spreading factor last; older firmware is always SF12
            sf = int(f[9]) if len(f) >= 10 and f[9].isdigit() else 12
            self.state["sf"] = sf if 7 <= sf <= 12 else 12
            self.state["rx_gain"] = f[10] if len(f) >= 11 and f[10] in ("ON", "OFF", "?") else None
            if first:
                self.send_clock()
            self.broadcast({"type": "state", "state": self.state})
        elif kind == "ST" and len(f) >= 3:
            try:
                text = bytes.fromhex(f[2]).decode("utf-8", "replace")
            except ValueError:
                return
            if self.capture is not None and text:
                self.capture_status = text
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
            if kind == "TX" and len(frame) == 17 and frame[:4] == b"LTX\x02":   # our own request went out
                ev.update(kind="longtx", what="asked", dur=frame[8])
                self.longtx_asked = (now, frame[8])
                self.longtx_heard = False
                asyncio.ensure_future(self._longtx_listen(now, frame[8]))
                self.record(ev)
                return
            if kind == "RX" and frame[:4] == b"LTXR":    # a station's burst (for us or for a Cardputer)
                ev.update(kind="longtx", what="heard", nick=clean(frame[4:]) or "?")
                if self.longtx_asked and now - self.longtx_asked[0] < self.longtx_asked[1] + LONGTX_LISTEN + 30:
                    self.longtx_heard = True
                self.record(ev)
                return
            nick, body, reply = decode(frame)
            ev["text"] = clean(body)
            if kind == "TX" and nick is not None and ev["text"] == POKE_TEXT:
                self.last_poke = ev["time"]
                if self.poke:
                    self.next_poke = now + self.poke
            if kind == "RX" and nick is not None and is_ping(ev["text"]):
                # tell the reply how well we heard this ping, so it can say so
                self.pong_heard(nick, ev.get("rssi"), ev.get("snr"))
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
        elif not self.longtx_answer:
            why = "LTX is off"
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
            self.osc("lc;L=%d;%s" % (round(dur / symbol_s(self.state["sf"])), burst.hex()))
            ev.update(ok=True, result="burst queued")
            log.info("long TX request accepted (clock skew %d s)", ev["skew"])
        self.record(ev)

    # ---- long-TX request to another station (from the web chat)
    def longtx_send(self, dur):
        """Ask another lorachat station (same key) for a dur s burst: the same
        hidden 17 byte v2 request the Cardputer sends, at the normal preamble."""
        key = self.longtx_key()
        if not key:
            return "No long-TX key on this station (%s)" % LONGTX_KEY
        if not self.ser:
            return "Heltec not connected"
        if self.longtx_asked and time.time() - self.longtx_asked[0] < self.longtx_asked[1] + LONGTX_GAP:
            return "Wait for the last request to finish (%d s)" % (
                self.longtx_asked[0] + self.longtx_asked[1] + LONGTX_GAP - time.time() + 1)
        if self.state.get("duty_ms", 0) + 1500 > DUTY_LIMIT_MS:
            return "Duty cycle limit reached, try again later"
        head = b"LTX\x02" + int(time.time()).to_bytes(4, "big") + bytes([dur])
        frame = head + hmac.new(key, head, hashlib.sha256).digest()[:8]
        self.osc("lc;L=20;%s" % frame.hex())          # 20 = normal preamble: a plain frame
        log.info("long TX request sent: %d s", dur)
        return None

    def longtx_answer_command(self, args):
        a = args[0].lower() if args else ""
        if a in ("on", "off"):
            self.longtx_answer = a == "on"
            self.save_settings()
            self.state["longtx_answer"] = self.longtx_answer
            self.broadcast({"type": "state", "state": self.state})
            log.info("long-TX answering %s", a)
        elif a:
            return ["Use /longtx answer on, /longtx answer off, or /longtx answer to show it"]
        return ["Answering long-TX requests from other stations: %s" % ("ON" if self.longtx_answer else "OFF")]

    async def _longtx_listen(self, t0, dur):
        await asyncio.sleep(dur + LONGTX_LISTEN)
        if self.longtx_asked and self.longtx_asked[0] == t0 and not self.longtx_heard:
            now = time.time()
            self.record({"ts": round(now, 1), "date": today(), "time": time.strftime("%H:%M:%S", time.localtime(now)),
                         "kind": "longtx", "what": "none", "dur": dur})

    # ---- poke
    async def poke_task(self):
        while True:
            await asyncio.sleep(1)
            now = time.time()
            if self.poke and now >= self.next_poke:
                # the TX event moves next_poke on by the full interval; this is the retry
                self.next_poke = now + min(self.poke, POKE_RETRY)
                if self.ser and self.state.get("duty_ms", 0) + 1500 < DUTY_LIMIT_MS:
                    self.osc("lc;S=-;" + POKE_TEXT.encode().hex())

    # ---- ping / pong
    def pong_heard(self, nick, rssi=None, snr=None):
        """Someone sent us a "ping". After a brief random pause (so several
        radios don't all answer at once) we reply, telling them how well we
        heard their ping."""
        if not self.pong or self.pong_pending or time.time() - self.last_pong < PONG_GAP:
            return
        self.pong_pending = True
        asyncio.ensure_future(self._pong(nick, rssi, snr))

    async def _pong(self, nick, rssi=None, snr=None):
        try:
            await asyncio.sleep(random.uniform(*PONG_DELAY))
            if not self.pong or not self.ser:
                return
            if self.state.get("duty_ms", 0) + PONG_AIRTIME_MS > DUTY_LIMIT_MS:
                log.info("/ping from %s not answered: duty cycle limit reached", nick)
                return
            text = pong_text(nick, rssi, snr)
            log.info("answering /ping from %s with %r", nick, text)
            self.last_pong = time.time()
            self.osc("lc;S=-;" + text.encode().hex())
        finally:
            self.pong_pending = False

    def pong_command(self, args):
        a = args[0].lower() if args else ""
        if a in ("on", "off"):
            self.pong = a == "on"
            self.save_settings()
            self.state["pong"] = self.pong
            self.broadcast({"type": "state", "state": self.state})
        elif a:
            return ["Use /pong (show), /pong on or /pong off"]
        return ["Ping answer %s: a %s heard from another node is answered with %s"
                % ("ON" if self.pong else "OFF", PING_TEXT, PONG_TEXT)]

    def poke_command(self, args):
        a = args[0].lower() if args else ""
        if a in ("off", "0"):
            self.poke = 0
        elif a == "on":
            self.poke = POKE_DEFAULT
        elif a.isdigit() and POKE_MIN <= int(a) <= 3600:
            self.poke = int(a)
        elif a:
            return ["Use /poke (one now), /poke on, /poke off or /poke N (%d-3600 s)" % POKE_MIN]
        else:                                    # plain /poke: send one now
            auto = "Automatic pokes: %s%s" % (("every %d s" % self.poke) if self.poke else "off",
                                               ", last sent %s" % self.last_poke if self.last_poke else "")
            if not self.ser:
                return ["Poke not sent: Heltec not connected", auto]
            if self.state.get("duty_ms", 0) + 1500 > DUTY_LIMIT_MS:
                return ["Poke not sent: duty cycle limit reached", auto]
            # a TX event of !poke also restarts the automatic interval from now
            self.osc("lc;S=-;" + POKE_TEXT.encode().hex())
            return ["Poke sent now (%s)" % POKE_TEXT, auto]
        self.save_settings()
        self.state["poke"] = self.poke
        self.broadcast({"type": "state", "state": self.state})
        if self.poke:
            self.next_poke = time.time() + 2               # first one right away
            return ["Poke every %d s (%s)" % (self.poke, POKE_TEXT)]
        return ["Poke off"]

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
        words = text.split()
        cmd = words[0].lower()
        if cmd in ("/exit", "/quit"):
            return f"{cmd} only works in the lorachat terminal"
        if cmd == PING_TEXT and len(words) == 1:   # goes out as a chat message, not a command
            if not self.ser:
                return "Heltec not connected"
            self.osc("lc;S=-;" + PING_TEXT.encode().hex())
            return None
        if cmd == "/pong":
            log.info("command from the web chat: %s", text)
            self.cmd_reply(ws, text, self.pong_command(words[1:]))
            return None
        if cmd == "/poke":                       # handled here, not by the firmware
            log.info("command from the web chat: %s", text)
            self.cmd_reply(ws, text, self.poke_command(words[1:]))
            return None
        if cmd == "/longtx" and len(words) > 1 and words[1].lower() == "answer":
            log.info("command from the web chat: %s", text)
            self.cmd_reply(ws, text, self.longtx_answer_command(words[2:]))
            return None
        if cmd == "/longtx":
            dur = LONGTX_DEF
            if len(words) > 1:
                if not words[1].isdigit() or not 5 <= int(words[1]) <= 30:
                    self.cmd_reply(ws, text, ["Use /longtx, /longtx N (5-30 s) or /longtx answer on|off"])
                    return None
                dur = int(words[1])
            log.info("command from the web chat: %s", text)
            err = self.longtx_send(dur)
            self.cmd_reply(ws, text, [err] if err else
                           ["Long TX request sent: asking for a %d s burst, watch the meter" % dur])
            return None
        if len(text) > 200:
            return "Command too long"
        if not self.ser:
            return "Heltec not connected"
        if self.capture is not None:
            return "Previous command still running, try again in a moment"
        log.info("command from the web chat: %s", text)
        self.capture = bytearray()
        self.capture_status = ""
        try:
            self.ser.write(b"\x15" + text.encode() + b"\r")
        except Exception as ex:
            self.capture = None
            log.warning("serial write failed: %s", ex)
            self.close_serial()
            return "Heltec not connected"
        asyncio.ensure_future(self._command_reply(text, ws))
        return None

    def cmd_reply(self, ws, text, lines):
        if ws is not None:
            asyncio.ensure_future(self._send(ws, json.dumps({"type": "cmd", "command": text, "lines": lines},
                                                            ensure_ascii=False)))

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
        if not lines and self.capture_status:      # refused: show why, not "(done)"
            lines.append(self.capture_status)
        if text.split()[0].lower() in ("/help", "/?"):
            lines += ["/longtx [N]  ask another lorachat station for an N s burst (5-30, default 5)",
                      "/longtx answer on|off  answer other stations' long-TX requests, now %s"
                      % ("on" if self.longtx_answer else "off"),
                      "/poke  send one %s now;  /poke on|off|N  automatic every N s (%d-3600, on = %d), now %s"
                      % (POKE_TEXT, POKE_MIN, POKE_DEFAULT, ("%d s" % self.poke) if self.poke else "off"),
                      "/ping  send %s (other nodes answer %s);  /pong on|off  answer a %s, now %s"
                      % (PING_TEXT, PONG_TEXT, PING_TEXT, "on" if self.pong else "off")]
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


# ------------------------------------------------------------------ signal log page


RX_BAD = {"CRC": "CRC error", "HDR": "header error", "LOST": "lost frame"}


def rx_row(e):
    """One row of the signal log page for a logged event, or None (not received)."""
    k = e.get("kind")
    text = ""
    if k == "rx":
        text = e.get("text", "")
        if e.get("nick") == "?":
            typ, m5 = "other LoRa", False
        elif text.strip() == "!poke":
            typ, m5 = "poke", True
        elif e.get("pos"):
            typ, m5 = "position", True
        else:
            typ, m5 = "chat", True
    elif k == "bad":
        typ, m5 = RX_BAD.get(e.get("what"), e.get("what") or "bad frame"), False
    elif k == "longtx" and e.get("what") == "request":
        typ, m5, text = "LTX request", True, e.get("result", "")
        if text.startswith("answering switched off"):      # older log lines
            text = "LTX is off"
    elif k == "longtx" and e.get("what") == "heard":
        typ, m5 = "LTX burst", True
    else:
        return None
    return {"ts": e.get("ts", 0), "time": e.get("time", ""), "nick": e.get("nick", ""), "type": typ,
            "rssi": e.get("rssi"), "snr": e.get("snr"), "text": text, "m5": m5}


async def api_rxdays(request):
    days = log_days()
    if today() not in days:
        days.append(today())
    return web.json_response({"days": days, "today": today()})


async def api_rx(request):
    """Received frames of one day, oldest first; after = only newer than this time stamp."""
    day = request.query.get("day", today())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise web.HTTPBadRequest()
    try:
        after = float(request.query.get("after", "0"))
    except ValueError:
        raise web.HTTPBadRequest()
    rows = [r for r in (rx_row(e) for e in read_day(day) if e.get("ts", 0) > after) if r]
    return web.json_response({"day": day, "today": today(), "rows": rows},
                             headers={"Cache-Control": "no-store"})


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
                           .replace("{{MAP_PORT}}", str(MAP_PORT)).replace("{{PAGE_VER}}", page_version(name)) \
                           .replace("{{RXLOG_PORT}}", str(RXLOG_PORT))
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

    rxapp = web.Application()
    rxapp.router.add_get("/", page("rxlog.html"))
    rxapp.router.add_get("/api/days", api_rxdays)
    rxapp.router.add_get("/api/rx", api_rx)
    rxapp.router.add_get("/textsize.js", textsize)

    for app, port in ((landing, LANDING_PORT), (chat, CHAT_PORT), (mapapp, MAP_PORT), (rxapp, RXLOG_PORT)):
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
        log.info("listening on :%d", port)

    await asyncio.gather(svc.serial_task(), svc.watch_pty(), svc.meter_task(), svc.poke_task())


if __name__ == "__main__":
    asyncio.run(main())
