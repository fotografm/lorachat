#!/usr/bin/env python3
"""
lorachat_gps.py - "lorachat GPS" for the M5Stack CardputerZero + Cap LoRa-1262.

The same open group chat as M5's built-in LoRa app (and the Heltec V3
LoRa_SimpleChat firmware), plus GPS position beacons sent as plain chat
text "!pos LAT,LON a<alt m> s<sats> v<km/h>".

Smart beaconing: with a GPS fix, a beacon every 60 s while moving (more than
50 m from the last beacon or faster than 5 km/h), every 10 min while standing
still. Without a fix no beacons are sent; typed chat always works.

Logs (one set per day) in ~/lorachat/:
  YYYY-MM-DD.gpx     own track + received positions as waypoints
  YYYY-MM-DD.jsonl   every message, fix and position (the GPX is built from it)

Keys
  type + Enter     send a message (max 116 characters)
  Tab              send a position beacon now
  Fn+F / Fn+X      scroll the messages up / down
  Esc twice        quit (radio to sleep, GPS stays powered)
Commands (type them, then Enter)
  /nick NAME       nickname (shared with M5's LoRa app)
  /power DBM       TX power -9..22 (default 22, as M5's app)
  /beacon on|off   position beacons on or off
  /help            list keys and commands

Radio (EU_868, as M5's app): 869.525 MHz, 125 kHz, SF12, CR 4/5, sync word
0x34, preamble 20, explicit header, CRC on. SX1262 on /dev/spidev0.1, RESET
GPIO26, BUSY GPIO22, DIO1 GPIO23, TCXO 1.8 V on DIO3, RF switch on DIO2.
GPS: /dev/ttyS0 115200 NMEA. Cap 5 V via ext_5v_out (radio + GPS),
antenna switch = PI4IOE5V6408 (I2C1 0x43) P0 HIGH.

Copyright (c) 2026 fotografm. MIT License, see LICENSE.
"""
import asyncio
import datetime
import json
import math
import os
import signal
import socket
import subprocess
import sys
import textwrap
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ── radio (must match M5's LoRa app, EU_868) ─────────────────────────────────
FREQ_MHZ  = 869.525
BW_KHZ    = 125.0
SF        = 12
CR        = 5           # 4/5
SYNC_WORD = 0x34        # RadioLib value -> registers 0x34 0x44
PREAMBLE  = 20
DUTY      = 0.10        # 869.4-869.65 MHz: 10 % per hour
DEFAULT_POWER = 22

MAX_NICK, MAX_MSG, PAYLOAD = 10, 116, 127

# ── beaconing ────────────────────────────────────────────────────────────────
MOVE_M        = 50      # moved this far since the last beacon = moving
MOVE_KMH      = 5.0
FAST_S        = 60      # beacon interval while moving
SLOW_S        = 600     # beacon interval while standing still
POKE_TEXT     = "!poke" # keep-alive / test frame (ct154 page hides it, shows its level)
POKE_DEFAULT  = 300     # s between pokes; /poke N, /poke off
POKE_MIN      = 30      # shortest interval (about 5 % of the 10 % duty limit)
FIX_MAX_AGE   = 5       # s; older GPS data = no fix
TRACK_S       = 15      # own track point at most every 15 s ...
TRACK_M       = 10      # ... when moved 10 m, or every 5 min anyway
GPX_EVERY_S   = 60      # rewrite the GPX file at most once a minute

# ── hardware ─────────────────────────────────────────────────────────────────
SPI_BUS, SPI_CS = 0, 1
GPIOCHIP = "/dev/gpiochip0"
PIN_RESET, PIN_BUSY, PIN_DIO1 = 26, 22, 23
CAP_5V = "/sys/class/leds/ext_5v_out/brightness"
I2C_BUS, IOEXP = 1, 0x43
GPS_DEV, GPS_BAUD = "/dev/ttyS0", 115200

FB_DEV  = "/dev/fb_lcd" if os.path.exists("/dev/fb_lcd") else "/dev/fb0"
KBD_DEV = "/dev/input/by-path/platform-3f804000.i2c-event"
W, H = 320, 170

BATT_DIR   = "/sys/class/power_supply/bq27220-0/"
BATT_GUARD = "/run/cz-batteryguard.json"    # written by cz-batteryguard (shutdown warnings)

HOME     = os.path.expanduser("~")
CFG      = os.path.join(HOME, ".config", "lorachat-gps", "config.json")
NICKFILE = os.path.join(HOME, ".config", "Cap-LoRa-1262", "nickname")
LOG_DIR  = os.path.join(HOME, "lorachat")

FONT_DIR = "/usr/share/fonts/truetype/dejavu/"
F_MONO   = ImageFont.truetype(FONT_DIR + "DejaVuSansMono.ttf", 11)
F_MONO_B = ImageFont.truetype(FONT_DIR + "DejaVuSansMono-Bold.ttf", 11)
F_HOST   = ImageFont.truetype(FONT_DIR + "DejaVuSansMono-Bold.ttf", 13)
F_SMALL  = ImageFont.truetype(FONT_DIR + "DejaVuSansMono.ttf", 9)

# Same colours as the lorachat terminal and web chat; no pale grey (too faint on this LCD)
BG, BAR = (0, 0, 0), (0, 0, 0)
WHITE  = (255, 255, 255)
GREEN  = (80, 255, 80)
HOSTG  = (102, 221, 102)
AMBER  = (255, 200, 60)
RED    = (255, 40, 40)
CH_W   = int(F_MONO.getlength("M"))
LINE   = 13
COLS   = (W - 8) // CH_W


def now():
    return time.monotonic()


def airtime_s(n_bytes, sf=SF, bw_hz=BW_KHZ * 1000, cr=CR, preamble=PREAMBLE):
    t_sym = (2 ** sf) / bw_hz
    de = 1 if t_sym > 0.016 else 0
    num = max(8 * n_bytes - 4 * sf + 28 + 16, 0)
    n_payload = 8 + math.ceil(num / (4 * (sf - 2 * de))) * cr
    return (preamble + 4.25) * t_sym + n_payload * t_sym


def haversine_m(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def dist_str(m):
    return "%d m" % m if m < 1000 else "%.1f km" % (m / 1000)


# ── chat protocol (M5 Cap-LoRa-1262 lora_chat_protocol.hpp) ──────────────────
def fnv1a(b):
    v = 2166136261
    for c in b:
        v ^= c
        v = (v * 16777619) & 0xFFFFFFFF
    return v


def encode(text, nick):
    t = text.encode("ascii", "replace")
    return bytes([0x80 | len(nick)]) + nick.encode() + t


def decode(frame):
    if frame:
        m = frame[0]
        nl = m & 0x7F
        if m & 0x80 and 0 < nl <= MAX_NICK and len(frame) > 1 + nl:
            nick = frame[1:1 + nl]
            if all(0x20 <= c <= 0x7E for c in nick):
                body, reply = frame[1 + nl:], None
                if len(body) > 9 and body[0] == 0x1D and all(c in b"0123456789ABCDEF" for c in body[1:9]):
                    reply, body = body[1:9].decode(), body[9:]
                return nick.decode(), body, reply
    return None, frame, None


def clean(b):
    s = b.decode("utf-8", "replace")
    return "".join(ch if ch >= " " and not ("\x7f" <= ch <= "\x9f") else "?" for ch in s)


def parse_pos(text):
    p = text.split()
    if len(p) < 2 or p[0] != "!pos" or "," not in p[1]:
        return None
    try:
        lat, lon = (float(x) for x in p[1].split(",", 1))
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    pos = {"lat": lat, "lon": lon}
    for tok in p[2:]:
        key = {"a": "alt", "s": "sats", "v": "kmh"}.get(tok[:1])
        if key:
            try:
                pos[key] = float(tok[1:])
            except ValueError:
                pass
    return pos


# ── SX1262 driver (spidev + libgpiod 2), from cardputerzero-pingpong ─────────
class SX1262:
    BW_CODE = {62.5: 0x03, 125.0: 0x04, 250.0: 0x05}
    TX_DONE, RX_DONE, PREAMBLE_DET, HDR_VALID, HDR_ERR, CRC_ERR, TIMEOUT = \
        0x001, 0x002, 0x004, 0x010, 0x020, 0x040, 0x200

    def __init__(self):
        import gpiod
        import spidev
        from gpiod.line import Direction, Value
        self._Value = Value
        self.spi = spidev.SpiDev()
        self.spi.open(SPI_BUS, SPI_CS)
        self.spi.max_speed_hz = 2_000_000
        self.spi.mode = 0
        self.gpio = gpiod.request_lines(GPIOCHIP, consumer="lorachat-gps", config={
            PIN_RESET: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
            PIN_BUSY: gpiod.LineSettings(direction=Direction.INPUT),
            PIN_DIO1: gpiod.LineSettings(direction=Direction.INPUT),
        })

    def _busy_wait(self, timeout=1.0):
        t = now()
        while self.gpio.get_value(PIN_BUSY) == self._Value.ACTIVE:
            if now() - t > timeout:
                raise IOError("SX1262 BUSY stuck high")
            time.sleep(0.0002)

    def cmd(self, op, data=()):
        self._busy_wait()
        self.spi.xfer2([op] + list(data))

    def read(self, op, params=(), n=1):
        self._busy_wait()
        r = self.spi.xfer2([op] + list(params) + [0] * (n + 1))
        return r[1 + len(params) + 1:]

    def write_reg(self, addr, data):
        self.cmd(0x0D, [addr >> 8, addr & 0xFF] + list(data))

    def read_reg(self, addr, n=1):
        return self.read(0x1D, [addr >> 8, addr & 0xFF], n)

    def reset(self):
        self.gpio.set_value(PIN_RESET, self._Value.INACTIVE)
        time.sleep(0.002)
        self.gpio.set_value(PIN_RESET, self._Value.ACTIVE)
        time.sleep(0.010)
        self._busy_wait()

    def begin(self, power):
        self.reset()
        self.cmd(0x80, [0x00])                          # SetStandby RC
        self.cmd(0x97, [0x02, 0x00, 0x01, 0x40])        # DIO3 TCXO 1.8 V, 5 ms
        self.cmd(0x89, [0x7F])                          # Calibrate all
        time.sleep(0.01)
        self._busy_wait()
        self.cmd(0x07, [0x00, 0x00])                    # ClearDeviceErrors
        self.cmd(0x8A, [0x01])                          # PacketType LoRa
        self.cmd(0x96, [0x01])                          # Regulator DC-DC
        self.cmd(0x9D, [0x01])                          # DIO2 = RF switch
        self.cmd(0x98, [0xD7, 0xDB])                    # CalibrateImage 863-870 MHz
        self.cmd(0x8F, [0x00, 0x00])                    # buffer base TX 0 / RX 0
        frf = int(round(FREQ_MHZ * 1e6 * (1 << 25) / 32e6))
        self.cmd(0x86, list(frf.to_bytes(4, "big")))    # SetRfFrequency
        self.cmd(0x95, [0x04, 0x07, 0x00, 0x01])        # PaConfig SX1262 (up to +22 dBm)
        v = self.read_reg(0x08D8)[0]                    # errata 15.2: PA clamping
        self.write_reg(0x08D8, [v | 0x1E])
        self.write_reg(0x08E7, [0x38])                  # OCP 140 mA (full 22 dBm)
        self.set_power(power)
        ldro = 1 if (2 ** SF) / (BW_KHZ * 1000) > 0.016 else 0
        self.cmd(0x8B, [SF, self.BW_CODE[BW_KHZ], CR - 4, ldro])   # ModulationParams
        self.set_packet(255)
        sw = ((SYNC_WORD & 0xF0) | 0x04, ((SYNC_WORD & 0x0F) << 4) | 0x04)
        self.write_reg(0x0740, sw)                      # LoRa sync word
        v = self.read_reg(0x0736)[0]                    # errata 15.4: IQ (normal)
        self.write_reg(0x0736, [v | 0x04])
        irq = self.TX_DONE | self.RX_DONE | self.PREAMBLE_DET | self.HDR_VALID | self.HDR_ERR | \
            self.CRC_ERR | self.TIMEOUT
        dio1 = self.TX_DONE | self.RX_DONE | self.HDR_ERR | self.CRC_ERR | self.TIMEOUT
        self.cmd(0x08, [irq >> 8, irq & 0xFF, dio1 >> 8, dio1 & 0xFF, 0, 0, 0, 0])
        err = self.read(0x17, (), 2)
        errs = (err[0] << 8) | err[1]
        if errs & ~0x0020:
            raise IOError("SX1262 device errors 0x%04X" % errs)
        self.cmd(0x07, [0x00, 0x00])

    def configured(self):
        """False after the chip lost its setup (cap 5 V switched off and on, brown-out):
        a reset SX1262 is back in FSK mode with the default sync word."""
        sw = ((SYNC_WORD & 0xF0) | 0x04, ((SYNC_WORD & 0x0F) << 4) | 0x04)
        return self.read(0x11, (), 1)[0] == 0x01 and tuple(self.read_reg(0x0740, 2)) == sw

    def set_power(self, dbm):
        self.cmd(0x8E, [dbm & 0xFF, 0x04])

    def set_packet(self, length):
        self.cmd(0x8C, [PREAMBLE >> 8, PREAMBLE & 0xFF, 0x00, length, 0x01, 0x00])

    def irq(self):
        r = self.read(0x12, (), 2)
        return (r[0] << 8) | r[1]

    def clear_irq(self):
        self.cmd(0x02, [0x03, 0xFF])

    def start_rx(self):
        self.cmd(0x80, [0x00])
        self.set_packet(255)
        self.clear_irq()
        self.cmd(0x82, [0xFF, 0xFF, 0xFF])              # RX continuous

    def dio1(self):
        return self.gpio.get_value(PIN_DIO1) == self._Value.ACTIVE

    def poll_rx(self):
        if not self.dio1():
            return None
        irq = self.irq()
        self.clear_irq()
        r = self.read(0x14, (), 3)                      # GetPacketStatus
        rssi = -r[0] / 2.0
        snr = (r[1] - 256 if r[1] > 127 else r[1]) / 4.0
        if irq & self.RX_DONE:
            length, start = self.read(0x13, (), 2)
            data = bytes(self.read(0x1E, [start], length)) if length else b""
            return {"event": "CRC" if irq & self.CRC_ERR else "RX", "data": data, "rssi": rssi, "snr": snr}
        if irq & self.HDR_ERR:
            return {"event": "HDR", "data": b"", "rssi": rssi, "snr": snr}
        return None

    def receiving(self):
        """A frame has started (valid header) and is still coming in."""
        irq = self.irq()
        return bool(irq & self.HDR_VALID) and not (irq & self.RX_DONE)

    def start_tx(self, data):
        self.cmd(0x80, [0x00])
        self.set_packet(len(data))
        self.cmd(0x0E, [0x00] + list(data))
        self.clear_irq()
        self.cmd(0x83, [0x00, 0x00, 0x00])

    def close(self):
        try:
            self.cmd(0x80, [0x00])
            self.cmd(0x84, [0x00])
        except Exception:
            pass
        for f in (self.gpio.release, self.spi.close):
            try:
                f()
            except Exception:
                pass


def cap_power_on():
    try:
        prev = open(CAP_5V).read().strip() != "0"
    except Exception:
        prev = True
    if not prev:
        with open(CAP_5V, "w") as f:
            f.write("1")
        time.sleep(0.5)
    import smbus
    b = smbus.SMBus(I2C_BUS)
    b.write_byte_data(IOEXP, 0x03, 0x01)
    b.write_byte_data(IOEXP, 0x07, 0xFE)
    b.write_byte_data(IOEXP, 0x05, 0x01)
    b.close()
    return prev


def cap_power_restore(prev):
    if not prev:
        try:
            with open(CAP_5V, "w") as f:
                f.write("0")
        except Exception:
            pass


def users_of(dev):
    try:
        out = subprocess.run(["fuser", dev], capture_output=True, text=True).stdout
    except Exception:
        return []
    names = []
    for pid in out.split():
        pid = pid.strip().rstrip("acefmr")
        if pid.isdigit() and int(pid) != os.getpid():
            try:
                names.append(open("/proc/%s/comm" % pid).read().strip())
            except Exception:
                names.append(pid)
    return names


# ── GPS (NMEA RMC + GGA) ─────────────────────────────────────────────────────
def nmea_ok(line):
    if not line.startswith("$") or "*" not in line:
        return False
    body, _, cs = line[1:].partition("*")
    c = 0
    for ch in body:
        c ^= ord(ch)
    try:
        return c == int(cs[:2], 16)
    except ValueError:
        return False


def nmea_deg(v, hemi):
    if not v:
        return None
    d = v.index(".") - 2
    deg = float(v[:d]) + float(v[d:]) / 60
    return -deg if hemi in ("S", "W") else deg


class Gps:
    def __init__(self):
        self.lat = self.lon = self.alt = None
        self.sats = 0
        self.kmh = 0.0
        self.rmc_ok = False
        self.quality = 0
        self.t_rmc = self.t_gga = 0.0
        self.antenna = ""
        self.inview = {}            # (talker, signal id) -> (satellites in view, monotonic)
        self.seen = False
        self.buf = b""

    def feed(self, data):
        self.buf += data
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            self.line(raw.decode("ascii", "replace").strip())
        if len(self.buf) > 1000:
            self.buf = b""

    def line(self, ln):
        if not nmea_ok(ln):
            return
        self.seen = True
        f = ln.split("*")[0].split(",")
        kind = f[0][3:]
        try:
            if kind == "RMC" and len(f) > 7:
                self.rmc_ok = f[2] == "A"
                if self.rmc_ok:
                    self.lat, self.lon = nmea_deg(f[3], f[4]), nmea_deg(f[5], f[6])
                    self.kmh = float(f[7] or 0) * 1.852
                self.t_rmc = now()
            elif kind == "GGA" and len(f) > 9:
                self.quality = int(f[6] or 0)
                self.sats = int(f[7] or 0)
                self.alt = float(f[9]) if f[9] else None
                self.t_gga = now()
            elif kind == "GSV" and len(f) > 3:
                sig = f[-1] if (len(f) - 4) % 4 == 1 else ""     # NMEA 4.1 signal id
                self.inview[(f[0][1:3], sig)] = (int(f[3] or 0), now())
            elif kind == "TXT" and len(f) > 4:
                self.antenna = f[4] if "ANTENNA" in f[4] else self.antenna
        except (ValueError, IndexError):
            pass

    def visible(self):
        """Satellites in view, all systems (GPS, GLONASS, BeiDou, ...); one count per
        system: with NMEA 4.1 the same satellite can be listed once per signal."""
        best = {}
        for (talker, sig), (n, t) in self.inview.items():
            if now() - t < FIX_MAX_AGE:
                best[talker] = max(best.get(talker, 0), n)
        return sum(best.values())

    def fix(self):
        return (self.rmc_ok and self.quality > 0 and self.lat is not None
                and now() - self.t_rmc < FIX_MAX_AGE and now() - self.t_gga < FIX_MAX_AGE)


# ── day logs ─────────────────────────────────────────────────────────────────
class DayLog:
    def __init__(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        self.gpx_written = 0.0
        self.dirty = False

    def day(self):
        return datetime.date.today().isoformat()

    def add(self, ev):
        ev = dict(ev, ts=round(time.time(), 1), date=self.day())
        with open(os.path.join(LOG_DIR, ev["date"] + ".jsonl"), "a") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        if ev["kind"] in ("trk", "pos_rx"):
            self.dirty = True

    def write_gpx(self, force=False):
        if not self.dirty or (not force and now() - self.gpx_written < GPX_EVERY_S):
            return
        day = self.day()
        trk, wpt = [], []
        try:
            for line in open(os.path.join(LOG_DIR, day + ".jsonl")):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e["kind"] == "trk":
                    trk.append(e)
                elif e["kind"] == "pos_rx":
                    wpt.append(e)
        except FileNotFoundError:
            return

        def t(e):
            return datetime.datetime.fromtimestamp(e["ts"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def x(s):
            return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        out = ['<?xml version="1.0" encoding="UTF-8"?>',
               '<gpx version="1.1" creator="lorachat GPS" xmlns="http://www.topografix.com/GPX/1/1">',
               "<metadata><name>lorachat %s</name></metadata>" % day]
        for e in wpt:
            p = e["pos"]
            out.append('<wpt lat="%.6f" lon="%.6f">%s<time>%s</time><name>%s %s</name></wpt>' % (
                p["lat"], p["lon"], "<ele>%s</ele>" % p["alt"] if "alt" in p else "", t(e),
                x(e["nick"]), time.strftime("%H:%M", time.localtime(e["ts"]))))
        out.append("<trk><name>own track %s</name><trkseg>" % day)
        for e in trk:
            out.append('<trkpt lat="%.6f" lon="%.6f">%s<time>%s</time><sat>%d</sat></trkpt>' % (
                e["lat"], e["lon"], "<ele>%.1f</ele>" % e["alt"] if e.get("alt") is not None else "",
                t(e), e.get("sats", 0)))
        out += ["</trkseg></trk>", "</gpx>", ""]
        path = os.path.join(LOG_DIR, day + ".gpx")
        with open(path + ".tmp", "w") as f:
            f.write("\n".join(out))
        os.replace(path + ".tmp", path)
        self.gpx_written = now()
        self.dirty = False


# ── battery ──────────────────────────────────────────────────────────────────
def read_battery():
    """Fuel gauge percentage + charging, and the cz-batteryguard warning if any."""
    b = {"pct": None, "charging": False, "level": "ok", "msg": ""}
    try:
        b["pct"] = max(0, min(100, int(open(BATT_DIR + "capacity").read())))
        b["charging"] = open(BATT_DIR + "status").read().strip() in ("Charging", "Full")
    except Exception:
        pass
    try:
        g = json.load(open(BATT_GUARD))
        if time.time() - g.get("ts", 0) < 90:
            b["level"], b["msg"] = g.get("level", "ok"), g.get("msg", "")
    except Exception:
        pass
    return b


def draw_battery(d, b, right):
    """Battery icon + percentage, right-aligned at x=right; returns its left edge."""
    p = b["pct"]
    txt = "--" if p is None else "%d%%" % p
    col = WHITE if p is None else GREEN if b["charging"] or p > 20 else AMBER if p > 8 else RED
    tw = int(F_MONO_B.getlength(txt))
    d.text((right - tw, 3), txt, font=F_MONO_B, fill=col)
    x1 = right - tw - 4             # icon: 18x9 body + nub on the right
    x0 = x1 - 20
    d.rectangle((x0, 4, x0 + 17, 13), outline=col, width=1)
    d.rectangle((x0 + 18, 7, x0 + 19, 10), fill=col)
    if p is not None:
        w = int(round(14 * p / 100))
        if w:
            d.rectangle((x0 + 2, 6, x0 + 1 + w, 11), fill=col)
    if b["charging"]:              # amber lightning bolt left of the icon
        x0 -= 10
        d.polygon([(x0 + 6, 2), (x0 + 1, 9), (x0 + 4, 9), (x0 + 2, 15), (x0 + 8, 7), (x0 + 5, 7)], fill=AMBER)
    return x0


# ── state + drawing ──────────────────────────────────────────────────────────
class State:
    def __init__(self):
        self.power = DEFAULT_POWER
        self.beacon = True
        self.poke = POKE_DEFAULT    # seconds between pokes, 0 = off
        self.load()
        try:
            self.nick = open(NICKFILE).read().strip()[:MAX_NICK] or "cardputer"
        except Exception:
            self.nick = "cardputer"
        self.lines = []             # (colour, text)
        self.scroll = 0
        self.compose = ""
        self.toast = ""
        self.toast_until = 0.0
        self.fatal = ""
        self.txlog = []             # (monotonic start, airtime s)
        self.last_beacon = None     # (lat, lon, monotonic)
        self.last_beacon_clock = ""
        self.next_poke = now() + 15     # first poke shortly after start
        self.last_poke_clock = ""
        self.last_track = None      # (lat, lon, monotonic)
        self.rx = self.tx = self.bad = 0
        self.last_rssi = None
        self.batt = {"pct": None, "charging": False, "level": "ok", "msg": ""}
        self.batt_read = 0.0
        self.batt_warned = 0.0

    def load(self):
        try:
            c = json.load(open(CFG))
            self.power = max(-9, min(22, int(c.get("power", self.power))))
            self.beacon = bool(c.get("beacon", self.beacon))
            p = int(c.get("poke", self.poke))
            self.poke = 0 if p <= 0 else max(POKE_MIN, min(3600, p))
        except Exception:
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(CFG), exist_ok=True)
            json.dump({"power": self.power, "beacon": self.beacon, "poke": self.poke}, open(CFG, "w"))
        except Exception:
            pass

    def add(self, colour, text):
        first = True
        for part in textwrap.wrap(text, COLS) or [""]:
            self.lines.append((colour, part if first else "  " + part))
            first = False
        self.lines = self.lines[-300:]

    def say(self, text, secs=3):
        self.toast, self.toast_until = text, now() + secs

    def duty_used(self):
        t = now()
        self.txlog = [x for x in self.txlog if t - x[0] < 3600]
        return sum(x[1] for x in self.txlog)


def render(st, gps, host):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    # title: hostname (green), app name (red), nick + clock
    d.text((3, 1), host, font=F_HOST, fill=HOSTG)
    x = 3 + int(F_HOST.getlength(host)) + 6
    d.text((x, 1), "lorachat", font=F_HOST, fill=RED)
    # GPS icon (red = no fix, green = fix) + satellites in view, then the clock
    x += int(F_HOST.getlength("lorachat")) + 10
    col = GREEN if gps.fix() else RED
    d.ellipse((x, 3, x + 11, 14), outline=col, width=2)
    d.ellipse((x + 4, 7, x + 7, 10), fill=col)
    d.line((x + 5, 0, x + 5, 3), fill=col, width=2)
    d.line((x + 5, 14, x + 5, 16), fill=col, width=2)
    d.line((x - 2, 8, x, 8), fill=col, width=2)
    d.line((x + 11, 8, x + 13, 8), fill=col, width=2)
    d.text((x + 17, 3), "%d" % gps.visible(), font=F_MONO_B, fill=col)
    clock = time.strftime("%H:%M")
    bx = draw_battery(d, st.batt, W - 3)
    d.text((bx - 6 - F_MONO_B.getlength(clock), 3), clock, font=F_MONO_B, fill=WHITE)
    # GPS / beacon line (amber)
    if gps.fix():
        g = "GPS %d sat %.5f,%.5f" % (gps.sats, gps.lat, gps.lon)
        col = GREEN
    elif gps.seen:
        g = "GPS no fix" + (" (%s)" % gps.antenna.lower() if gps.antenna else "") + " - no beacons"
        col = AMBER
    else:
        g = "GPS not answering - no beacons"
        col = RED
    d.text((3, 17), g[:COLS], font=F_MONO, fill=col)
    if not st.beacon:
        b = "bcn OFF"
    elif st.last_beacon_clock:
        b = "bcn %s" % st.last_beacon_clock[:5]
    else:
        b = "bcn on"
    if not st.poke:
        b += " poke OFF"
    else:
        b += " poke %s" % (st.last_poke_clock[:5] if st.last_poke_clock else "on")
    b += " %+ddBm %.1f%% rx %d tx %d" % (st.power, st.duty_used() / 36, st.rx, st.tx)
    d.text((3, 29), b[:COLS], font=F_MONO, fill=AMBER)
    d.line((0, 42, W, 42), fill=(40, 90, 40))
    # messages
    top, bottom = 44, H - 12 - LINE - 2
    rows = (bottom - top) // LINE
    st.scroll = max(0, min(st.scroll, max(0, len(st.lines) - rows)))
    view = st.lines[max(0, len(st.lines) - rows - st.scroll): len(st.lines) - st.scroll]
    for i, (col, txt) in enumerate(view):
        d.text((3, top + i * LINE), txt[:COLS], font=F_MONO_B if col in (WHITE, GREEN) else F_MONO, fill=col)
    # compose line
    y = H - 12 - LINE - 1
    d.line((0, y - 2, W, y - 2), fill=(40, 90, 40))
    shown = st.compose[-(COLS - 9):]
    d.text((3, y), "> " + shown + "_", font=F_MONO_B, fill=WHITE)
    cnt = "%d/%d" % (len(st.compose), MAX_MSG)
    d.text((W - 3 - F_MONO.getlength(cnt), y), cnt, font=F_MONO, fill=AMBER)
    # hint bar (black on green, as the terminal's status bar)
    d.rectangle((0, H - 11, W, H), fill=GREEN)
    hint = "Enter send  Tab pos now  Fn+F/X scroll  /help  Esc x2 quit"
    d.text((3, H - 11), hint, font=F_SMALL, fill=(0, 0, 0))
    alarm = st.fatal or (st.batt["msg"] if st.batt["level"] == "off" else "")
    msg = alarm or (st.toast if st.toast and now() < st.toast_until else "")
    if msg:
        lines = textwrap.wrap(msg, 40)[:5]
        hh = 10 + 14 * len(lines)
        y0 = (H - hh) // 2
        d.rectangle((14, y0, W - 14, y0 + hh), fill=(40, 10, 10) if alarm else (10, 40, 10),
                    outline=RED if alarm else GREEN)
        for i, ln in enumerate(lines):
            d.text((22, y0 + 5 + 14 * i), ln, font=F_MONO_B, fill=RED if alarm else GREEN)
    return img


def to_rgb565(img):
    a = np.asarray(img, dtype=np.uint16)
    v = ((a[:, :, 0] >> 3) << 11) | ((a[:, :, 1] >> 2) << 5) | (a[:, :, 2] >> 3)
    return v.astype("<u2").tobytes()


# ── keyboard (from cardzero LXMF Chat) ───────────────────────────────────────
PLAIN = {"SPACE": " ", "COMMA": ",", "DOT": ".", "SLASH": "/", "SEMICOLON": ";",
         "APOSTROPHE": "'", "LEFTBRACE": "[", "RIGHTBRACE": "]", "BACKSLASH": "\\",
         "GRAVE": "`", "MINUS": "-", "EQUAL": "=",
         "KPPLUS": "+", "KPMINUS": "-", "KPASTERISK": "*", "KPDOT": ".", "KPSLASH": "/"}
SHIFTED = {"1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&", "8": "*",
           "9": "(", "0": ")", "COMMA": "<", "DOT": ">", "SLASH": "?", "SEMICOLON": ":",
           "APOSTROPHE": '"', "LEFTBRACE": "{", "RIGHTBRACE": "}", "BACKSLASH": "|",
           "GRAVE": "~", "MINUS": "_", "EQUAL": "+"}
# Sym layer codes (CardputerZero overlay keymap1); table from cz-desk-mode (MIT, InstantComet)
SYM_CHAR = {
    26: "!", 27: "@", 39: "#", 40: "$", 41: "%", 43: "^", 51: "&", 52: "*", 53: "(", 94: ")",
    55: "~", 69: "`", 70: "_", 71: "-", 72: "+", 73: "=", 74: "[", 75: "]", 76: "{", 77: "}",
    79: ";", 80: ":", 81: "'", 82: '"', 83: "<", 85: ">", 86: "\\", 89: "|", 90: ",", 91: ".",
    92: "/", 93: "?",
}
MODIFIERS = {"CD", "DVD", "LEFTCTRL", "LEFTALT", "RIGHTCTRL", "RIGHTALT"}   # CD = Sym, DVD = Fn


def key_char(name, shift):
    if len(name) == 1 and name.isalpha():
        return name.upper() if shift else name.lower()
    if len(name) == 1 and name.isdigit():
        return SHIFTED[name] if shift else name
    if name.startswith("KP") and name[2:].isdigit():
        return name[2:]
    if shift and name in SHIFTED:
        return SHIFTED[name]
    return PLAIN.get(name)


# ── app ──────────────────────────────────────────────────────────────────────
class App:
    def __init__(self):
        self.st = State()
        self.gps = Gps()
        self.log = DayLog()
        self.host = socket.gethostname()
        self.radio = None
        self.cap_prev = True
        self.gps_ser = None
        self.quit = asyncio.Event()
        self.dirty = asyncio.Event()
        self.shift = False
        self.esc_t = 0.0
        self.queue = []            # texts waiting to be sent
        self.beacon_now = False
        self.hdr_since = 0.0
        self.radio_checked = 0.0

    def mark(self):
        self.dirty.set()

    # radio + GPS
    def open_hw(self):
        users = users_of("/dev/spidev0.1")
        if users:
            raise IOError("Radio busy: %s. Close it (M5 LoRa app, LXMF Chat...), then reopen lorachat."
                          % ", ".join(sorted(set(users))))
        self.cap_prev = cap_power_on()
        self.radio = SX1262()
        self.radio.begin(self.st.power)
        self.radio.start_rx()
        import serial
        try:
            self.gps_ser = serial.Serial(GPS_DEV, GPS_BAUD, timeout=0)
            asyncio.get_running_loop().add_reader(self.gps_ser.fileno(), self.on_gps)
        except Exception as e:
            self.st.add(RED, "GPS: %s" % e)

    def on_gps(self):
        try:
            data = self.gps_ser.read(4096)
        except Exception:
            return
        had = self.gps.fix()
        self.gps.feed(data)
        if self.gps.fix() != had:
            self.st.add(AMBER, time.strftime("%H:%M ") + ("GPS fix" if self.gps.fix() else "GPS fix lost"))
            self.mark()

    def check_radio(self, force=False):
        """Set the radio up again if it was reset under us. Returns True when ready."""
        self.radio_checked = now()
        try:
            if not force and self.radio.configured():
                return True
            cap_power_on()                      # 5 V + antenna switch (the I/O expander resets too)
            self.radio.begin(self.st.power)
            self.radio.start_rx()
            self.hdr_since = 0.0
            self.st.add(AMBER, time.strftime("%H:%M ") + "radio was reset - set up again")
            self.mark()
            return True
        except Exception as e:
            self.st.add(RED, time.strftime("%H:%M ") + "radio not answering: %s" % e)
            self.mark()
            return False

    async def transmit(self, text, retry=True):
        st, r = self.st, self.radio
        if not self.check_radio():
            st.add(RED, "TX failed: " + text[:30])
            return False
        frame = encode(text, st.nick)
        air = airtime_s(len(frame))
        if st.duty_used() + air > DUTY * 3600:
            st.say("Duty cycle limit (10%/h): try later")
            return False
        t0 = now()
        while r.receiving() and now() - t0 < 6:      # don't talk over an incoming frame
            await asyncio.sleep(0.05)
        r.start_tx(frame)
        t0 = now()
        ok = False
        while now() - t0 < air + 2.0:
            if r.dio1() and r.irq() & SX1262.TX_DONE:
                ok = True
                break
            await asyncio.sleep(0.01)
        r.start_rx()
        if not ok:
            if retry and self.check_radio(force=True):
                return await self.transmit(text, retry=False)
            st.add(RED, "TX failed: " + text[:30])
            return False
        st.txlog.append((t0, air))
        st.tx += 1
        return True

    def handle_rx(self, ev):
        st = self.st
        clock = time.strftime("%H:%M")
        if ev["event"] != "RX":
            st.bad += 1
            st.add(AMBER, "%s %s error %.0f dBm" % (clock, "CRC" if ev["event"] == "CRC" else "header", ev["rssi"]))
            self.log.add({"kind": "bad", "what": ev["event"], "rssi": ev["rssi"]})
            return
        st.rx += 1
        st.last_rssi = ev["rssi"]
        nick, body, reply = decode(ev["data"])
        text = clean(body)
        sig = " %.0fdBm" % ev["rssi"]
        if nick is None:
            st.add(AMBER, "%s ? %s%s" % (clock, text, sig))
            self.log.add({"kind": "rx", "nick": "?", "text": text, "rssi": ev["rssi"], "snr": ev["snr"]})
            return
        pos = parse_pos(text)
        if pos:
            where = "%.5f,%.5f" % (pos["lat"], pos["lon"])
            if self.gps.fix():
                where += " %s away" % dist_str(haversine_m((self.gps.lat, self.gps.lon), (pos["lat"], pos["lon"])))
            st.add(WHITE, "%s <%s> pos %s%s" % (clock, nick, where, sig))
            self.log.add({"kind": "pos_rx", "nick": nick, "pos": pos, "rssi": ev["rssi"], "snr": ev["snr"]})
            self.log.write_gpx()
            return
        line = "%s <%s> %s%s" % (clock, nick, text, sig)
        if reply:
            line += " (reply)"
        st.add(WHITE, line)
        self.log.add({"kind": "rx", "nick": nick, "text": text, "reply": reply, "rssi": ev["rssi"], "snr": ev["snr"]})

    def beacon_due(self):
        st, g = self.st, self.gps
        if not g.fix():
            return False
        if self.beacon_now:
            return True
        if not st.beacon:
            return False
        if st.last_beacon is None:
            return True
        lat, lon, t = st.last_beacon
        moving = g.kmh > MOVE_KMH or haversine_m((lat, lon), (g.lat, g.lon)) > MOVE_M
        return now() - t >= (FAST_S if moving else SLOW_S)

    def track_point(self):
        st, g = self.st, self.gps
        if not g.fix():
            return
        if st.last_track:
            lat, lon, t = st.last_track
            if now() - t < TRACK_S:
                return
            if haversine_m((lat, lon), (g.lat, g.lon)) < TRACK_M and now() - t < 300:
                return
        st.last_track = (g.lat, g.lon, now())
        self.log.add({"kind": "trk", "lat": round(g.lat, 6), "lon": round(g.lon, 6), "alt": g.alt,
                      "sats": g.sats, "kmh": round(g.kmh, 1)})
        self.log.write_gpx()

    async def radio_loop(self):
        st = self.st
        while not self.quit.is_set():
            if now() - self.radio_checked > 5:
                self.check_radio()
            ev = self.radio.poll_rx()
            if ev:
                self.handle_rx(ev)
                self.mark()
            # header seen but frame never finished: restart RX (as the Heltec firmware)
            if self.radio.receiving():
                if not self.hdr_since:
                    self.hdr_since = now()
                elif now() - self.hdr_since > 6:
                    st.bad += 1
                    st.add(AMBER, time.strftime("%H:%M ") + "lost frame (header only)")
                    self.radio.start_rx()
                    self.hdr_since = 0.0
                    self.mark()
            else:
                self.hdr_since = 0.0
            if self.queue:
                text = self.queue.pop(0)
                if await self.transmit(text):
                    st.add(GREEN, "%s [%s] %s" % (time.strftime("%H:%M"), st.nick, text))
                    self.log.add({"kind": "tx", "nick": st.nick, "text": text})
                else:
                    st.compose = text if not st.compose else st.compose
                self.mark()
            elif self.beacon_due():
                g = self.gps
                text = "!pos %.5f,%.5f" % (g.lat, g.lon)
                if g.alt is not None:
                    text += " a%.0f" % g.alt
                text += " s%d v%.0f" % (g.sats, g.kmh)
                manual = self.beacon_now
                self.beacon_now = False
                if await self.transmit(text):
                    st.last_beacon = (g.lat, g.lon, now())
                    st.last_beacon_clock = time.strftime("%H:%M:%S")
                    self.log.add({"kind": "tx", "nick": st.nick, "text": text})
                    if manual:
                        st.say("Position sent", 1.5)
                else:
                    st.last_beacon = (g.lat, g.lon, now())   # retry at the next interval
                self.mark()
            elif self.beacon_now:
                self.beacon_now = False
                st.say("No GPS fix - position not sent")
                self.mark()
            elif st.poke and now() >= st.next_poke:
                # poke: not shown in the chat (it would fill it), only in the status line + log
                if await self.transmit(POKE_TEXT):
                    st.last_poke_clock = time.strftime("%H:%M:%S")
                    self.log.add({"kind": "tx", "nick": st.nick, "text": POKE_TEXT})
                    st.next_poke = now() + st.poke
                else:
                    st.next_poke = now() + min(st.poke, 60)   # duty limit / radio trouble: retry
                self.mark()
            self.track_point()
            await asyncio.sleep(0.02)

    def command(self, line):
        st = self.st
        cmd, _, arg = line.partition(" ")
        arg = arg.strip()
        if cmd in ("/help", "/?"):
            for t in ("Enter send, Tab position now, Fn+F/X scroll, Esc twice quit",
                      "/nick NAME  nickname, now %s" % st.nick,
                      "/power DBM  TX power -9..22, now %+d" % st.power,
                      "/beacon on|off  position beacons, now %s" % ("on" if st.beacon else "off"),
                      "/poke on|off|N  '!poke' every N s (%d-3600, on = %d), now %s"
                      % (POKE_MIN, POKE_DEFAULT, ("%d s" % st.poke) if st.poke else "off"),
                      "Beacons only with a GPS fix: every 60 s moving, 10 min still",
                      "Logs: ~/lorachat/YYYY-MM-DD.gpx + .jsonl"):
                st.add(AMBER, t)
        elif cmd == "/nick":
            if not (1 <= len(arg) <= MAX_NICK) or not all(" " <= c <= "~" for c in arg):
                st.say("Nickname: 1-10 plain characters")
                return
            st.nick = arg
            os.makedirs(os.path.dirname(NICKFILE), exist_ok=True)
            with open(NICKFILE, "w") as f:
                f.write(arg)
            st.add(AMBER, "Nickname is now " + arg)
        elif cmd == "/power":
            try:
                p = int(arg)
            except ValueError:
                p = None
            if p is None or not -9 <= p <= 22:
                st.say("Power: -9..22 dBm")
                return
            st.power = p
            self.radio.set_power(p)
            st.save()
            st.add(AMBER, "TX power %+d dBm" % p)
        elif cmd == "/beacon":
            if arg not in ("on", "off"):
                st.say("Use /beacon on or /beacon off")
                return
            st.beacon = arg == "on"
            st.save()
            st.add(AMBER, "Position beacons " + arg)
        elif cmd == "/poke":
            if arg == "off":
                st.poke = 0
            elif arg == "on":
                st.poke = POKE_DEFAULT
            else:
                try:
                    n = int(arg)
                except ValueError:
                    n = None
                if n is None or not POKE_MIN <= n <= 3600:
                    st.say("Use /poke on, /poke off or /poke N (%d-3600 s)" % POKE_MIN)
                    return
                st.poke = n
            st.save()
            if st.poke:
                st.next_poke = now() + 2                  # first one right away
                st.add(AMBER, "Poke every %d s (%s)" % (st.poke, POKE_TEXT))
            else:
                st.add(AMBER, "Poke off")
        else:
            st.say("Unknown command, try /help")

    async def on_key(self, name, code=None):
        st = self.st
        if st.fatal:
            self.quit.set()
            return
        if name in MODIFIERS:
            return
        if name == "ESC":
            if now() - self.esc_t < 2:
                self.quit.set()
            else:
                self.esc_t = now()
                st.say("Press Esc again to quit", 2)
        elif name == "ENTER":
            text = st.compose.strip()
            if text.startswith("/"):
                self.command(text)
                st.compose = ""
            elif text:
                if len(text) + len(st.nick) + 1 > PAYLOAD:
                    st.say("Too long with this nickname")
                else:
                    self.queue.append(text)
                    st.compose, st.scroll = "", 0
        elif name == "TAB":
            self.beacon_now = True
        elif name in ("BACKSPACE", "DELETE"):
            st.compose = st.compose[:-1]
        elif name == "UP":
            st.scroll += 1
        elif name == "DOWN":
            st.scroll = max(0, st.scroll - 1)
        elif name == "PAGEUP":
            st.scroll += 6
        elif name == "PAGEDOWN":
            st.scroll = max(0, st.scroll - 6)
        else:
            ch = SYM_CHAR.get(code) if code in SYM_CHAR else key_char(name, self.shift)
            if ch is not None and len(st.compose) < (200 if st.compose.startswith("/") else MAX_MSG):
                st.compose += ch
        self.mark()

    async def kbd_loop(self):
        import evdev
        from evdev import ecodes
        dev = evdev.InputDevice(KBD_DEV)
        try:
            dev.grab()
        except Exception:
            pass
        try:
            async for ev in dev.async_read_loop():
                if ev.type != ecodes.EV_KEY:
                    continue
                n = ecodes.KEY.get(ev.code, str(ev.code))
                n = (n[0] if isinstance(n, (list, tuple)) else n).replace("KEY_", "")
                if n in ("LEFTSHIFT", "RIGHTSHIFT"):
                    self.shift = ev.value != 0
                    continue
                if ev.value in (1, 2):
                    await self.on_key(n, ev.code)
                if self.quit.is_set():
                    break
        finally:
            try:
                dev.ungrab()
            except Exception:
                pass

    async def render_loop(self):
        last = 0.0
        while not self.quit.is_set():
            try:
                await asyncio.wait_for(self.dirty.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            if not self.dirty.is_set() and now() - last < 5:
                continue
            self.dirty.clear()
            last = now()
            st = self.st
            if last - st.batt_read >= 10:
                st.batt, st.batt_read = read_battery(), last
                # low-battery warning from cz-batteryguard: pop up for 8 s once a minute
                # (and one line in the chat when it starts)
                if st.batt["level"] == "warn" and last - st.batt_warned >= 60:
                    if st.batt_warned == 0.0:
                        st.add(RED, time.strftime("%H:%M ") + st.batt["msg"])
                    st.say(st.batt["msg"], 8)
                    st.batt_warned = last
                elif st.batt["level"] == "ok":
                    st.batt_warned = 0.0
            self.fb.seek(0)
            self.fb.write(to_rgb565(render(self.st, self.gps, self.host)))
            await asyncio.sleep(0.03)

    async def run(self):
        loop = asyncio.get_running_loop()
        for s in (signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(s, self.quit.set)
        self.fb = open(FB_DEV, "r+b", buffering=0)
        tasks = [asyncio.create_task(self.render_loop()), asyncio.create_task(self.kbd_loop())]
        try:
            self.open_hw()
            self.st.add(AMBER, "lorachat GPS - 869.525 SF12, nick %s" % self.st.nick)
            self.mark()
            tasks.append(asyncio.create_task(self.radio_loop()))
        except Exception as e:
            self.st.fatal = "%s  (any key quits)" % e
            self.mark()
        await self.quit.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.shutdown()

    def shutdown(self):
        try:
            self.log.write_gpx(force=True)
        except Exception:
            pass
        if self.gps_ser:
            try:
                asyncio.get_event_loop().remove_reader(self.gps_ser.fileno())
            except Exception:
                pass
            self.gps_ser.close()
        if self.radio:
            self.radio.close()
            self.radio = None
            # The cap's 5 V stays ON on purpose: the GPS keeps tracking and keeps its
            # satellite data, so the next start has a fix at once (costs ~52 mA).
            # The SX1262 itself is asleep. Other apps (M5 LoRa/GPS) may still switch it off.
        try:
            self.fb.seek(0)
            self.fb.write(b"\x00" * (W * H * 2))
            self.fb.close()
        except Exception:
            pass


def snapshot(path):
    st = State()
    st.nick = "cardputer"
    st.add(AMBER, "lorachat GPS - 869.525 SF12, nick cardputer")
    st.add(WHITE, "11:02 <balcony> hello from the balcony -47dBm")
    st.add(GREEN, "11:03 [cardputer] hello back, walking to the shop now")
    st.add(WHITE, "11:05 <user> pos 52.51234,13.40123 1.2 km away -88dBm")
    st.add(AMBER, "11:06 CRC error -119 dBm")
    st.compose = "on my way"
    st.last_beacon_clock = "11:06:12"
    st.batt = {"pct": int(os.environ.get("SNAP_BATT", 57)), "charging": bool(os.environ.get("SNAP_CHG")),
               "level": "ok", "msg": ""}
    g = Gps()
    g.lat, g.lon, g.sats, g.quality, g.rmc_ok, g.seen = 52.52001, 13.40502, 9, 1, True, True
    g.t_rmc = g.t_gga = now()
    g.inview = {("GP", ""): (8, now()), ("GB", ""): (6, now())}
    render(st, g, socket.gethostname()).save(path)


def main():
    if "--snapshot" in sys.argv:
        snapshot(sys.argv[sys.argv.index("--snapshot") + 1])
        return
    app = App()
    try:
        asyncio.run(app.run())
    except KeyboardInterrupt:
        app.shutdown()


if __name__ == "__main__":
    main()
