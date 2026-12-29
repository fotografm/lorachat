# lorachat

Simple public chat over LoRa, compatible with the built-in **"LoRa" app on
the M5Stack CardputerZero** (Cap LoRa-1262, EU_868 settings).

**This repository contains three different versions of the chat.** All three
use exactly the same on-air format, so they talk to each other and to the
stock M5 LoRa app:

1. **CardputerZero with the GNSS/LoRa Cap: [lorachat GPS](#10-lorachat-gps-cardputerzero-app).**
   A launcher app for the CardputerZero. Chat, plus GPS positioning:
   smart position beacons (only when it has a fix), a GPS status icon with
   the satellite count, and a daily GPX log of its own track and of the
   positions it hears.
2. **Heltec WiFi LoRa 32 V3: [Heltec firmware](#3-heltec-v3-firmware).**
   Firmware you flash to the Heltec. The whole chat runs inside the board:
   plug it into any computer over USB and chat from a plain serial terminal
   such as `picocom`. No GPS is possible with this version. The optional
   [lorachat terminal client](#8-lorachat-terminal-client) is only a small
   launcher for it that sets the Heltec clock and quits cleanly.
3. **Debian-based machine: [lorachatd service](#9-lorachatd-service-web-chat-map-logs).**
   An always-on service for a Debian machine or container, with a Heltec V3
   (running the firmware above) attached by USB as its radio. Besides the
   simple chat, in a web browser, it decodes the GPS position beacons and
   plots them as tracks on a map. The map page uses OpenStreetMap tiles, and
   the positions, logs and daily GPX files are stored on the machine itself.

The Heltec firmware also exists as a **separate sketch for the Seeed XIAO
ESP32S3 & Wio-SX1262 kit**, with the same chat, commands and channel check,
but no display:
see [XIAO ESP32S3 + Wio-SX1262 firmware](#4-xiao-esp32s3--wio-sx1262-firmware-xiao-only).

A fourth, receive-only companion lives in its own repository:
**[lorachat-sdr-monitor](https://github.com/fotografm/lorachat-sdr-monitor)**, a
passive monitor that decodes the same chat (and every other LoRa frame on the
channel) from an RTL-SDR running in OpenWebRX+, with the same web chat, map and
GPX files.

The M5 app is a plain public chat: no connection, handshake, addressing or
encryption. Every message is a broadcast that anyone on the same settings can
read.

| Version | Runs on | GPS |
|---|---|---|
| [lorachat GPS](#10-lorachat-gps-cardputerzero-app) | CardputerZero + Cap LoRa-1262 (GNSS + LoRa) | sends position beacons, logs GPX |
| [Heltec firmware](#3-heltec-v3-firmware) (+ [lorachat terminal](#8-lorachat-terminal-client)) | Heltec V3 + any computer with a serial terminal | none |
| [lorachatd service](#9-lorachatd-service-web-chat-map-logs) | Debian machine or container + Heltec V3 | decodes beacons, map, GPX |

> **Disclaimer:** use this repository entirely at your own risk. The author
> cannot be held responsible for any damage, including a bricked Heltec,
> CardputerZero or Cap, lost data or settings, or misuse of the radio. See
> [Disclaimer](#15-disclaimer).

```
Heltec terminal (picocom / lorachat)

 lorachat  LoRa simple chat  -  nick: base
#1   09:09:32 <walker> hello from the cardputer
     -48 dBm  SNR 9.5 dB
#2   09:10:05 [base] hello back
#3   09:11:40 <walker> !pos 52.52001,13.40502 a34 s9 v4
     -61 dBm  SNR 8.0 dB
-- 869.525 SF12/125k 22dBm -- duty 0.4% -- last -61dBm 8.0dB -- rx 2 tx 1 bad 0 --
> type here
 Enter=send  /help  Ctrl+L=redraw                                         10/116
```

---

## Contents

1. [What you need](#1-what-you-need)
2. [Radio settings and packet format](#2-radio-settings-and-packet-format)
3. [Heltec V3 firmware](#3-heltec-v3-firmware)
4. [XIAO ESP32S3 + Wio-SX1262 firmware (XIAO only)](#4-xiao-esp32s3--wio-sx1262-firmware-xiao-only)
5. [Heltec V4.2 firmware (V4.2 only)](#5-heltec-v42-firmware-v42-only)
6. [RAK4631 firmware (RAK4631 only)](#6-rak4631-firmware-rak4631-only)
7. [Station G2 firmware (Station G2 only)](#7-station-g2-firmware-station-g2-only)
8. [lorachat terminal client](#8-lorachat-terminal-client)
9. [lorachatd service: web chat, map, logs](#9-lorachatd-service-web-chat-map-logs)
10. [lorachat GPS: CardputerZero app](#10-lorachat-gps-cardputerzero-app)
11. [Position messages](#11-position-messages)
12. [Notes and quirks](#12-notes-and-quirks)
13. [Repository layout](#13-repository-layout)
14. [Licence](#14-licence)
15. [Disclaimer](#15-disclaimer)

---

## 1. What you need

- **Heltec WiFi LoRa 32 V3** (ESP32-S3 + SX1262) with an 868 MHz antenna, for
  the firmware, terminal and service. On Linux it shows up as `/dev/ttyUSB0`
  (CP210x, `10c4:ea60`).
- Or, instead of the Heltec for the firmware and terminal: a **Seeed XIAO
  ESP32S3 & Wio-SX1262 kit** with its 868 MHz antenna. It has its own sketch
  and section: [section 4](#4-xiao-esp32s3--wio-sx1262-firmware-xiao-only).
- Or a **Heltec WiFi LoRa 32 V4.2** (not V4.3) with an 868 MHz antenna. It
  has its own sketch and section:
  [section 5](#5-heltec-v42-firmware-v42-only). On Linux it shows up as
  `/dev/ttyACM0` (`303a:1001`).
- Or a **RAKwireless RAK4631** on a WisBlock base board, with an 868 MHz
  antenna. It has its own sketch and section:
  [section 6](#6-rak4631-firmware-rak4631-only).
- Or a **BQ Station G2** (with a strong transmit amplifier), its 9-19 V supply
  and an 868 MHz antenna. It has its own sketch and section:
  [section 7](#7-station-g2-firmware-station-g2-only).
- **M5Stack CardputerZero with the Cap LoRa-1262** (SX1262 + ATGM336H GPS)
  for the M5 LoRa app and for lorachat GPS. The M5 LoRa app must be **1.0.4 or
  later** (1.0.1, as on the first images, fails with "PI4IO / POL write
  fail"), region **EU_868**.
- For the service: a Debian 13 machine, VM or container with the Heltec
  attached.

All parts are set for the European 869.4-869.65 MHz sub-band (10 % duty
cycle). Check your local rules before using them elsewhere.

## 2. Radio settings and packet format

Same as the M5 app's EU_868 region:

| Setting | Value |
|---|---|
| Frequency | 869.525 MHz |
| Bandwidth | 125 kHz |
| Spreading factor | 12 (default; `/sf N` sets 7-12, see [below](#spreading-factor)) |
| Coding rate | 4/5 |
| Sync word | 0x34 (RadioLib value; SX126x registers `0x34 0x44`) |
| Preamble | 20 symbols |
| Header / CRC / IQ | explicit / on / normal |
| Low data rate optimisation | on (automatic at SF12/125 kHz) |
| Duty cycle | 10 % per rolling hour, enforced by every part |

A message takes about 1.4 s (short text) to 4.4 s (full 127-byte frame) on
air. A position beacon takes about 2.5 s.

Packet:

```
byte 0         0x80 | nickname length
next N bytes   nickname (1-10 printable ASCII)
optional       0x1D + 8 upper-case hex digits = FNV-1a 32-bit hash of the
               text being replied to (the text only, not the nickname)
rest           message text (max 116 bytes, 107 with a reply reference)
```

### Spreading factor

`/sf 8` (any of 7-12) changes the spreading factor of **that station only**,
at once and without reflashing; plain `/sf` shows it. It is kept in flash (Cardputer:
in its settings file). It works in the Heltec and XIAO terminal, in the web chat
and in lorachat GPS. New and erased boards start on SF12.

**All stations must use the same value:** stations on different spreading
factors do not hear each other. Agree the time of a change, and what to go
back to, by some other means than lorachat. The stock M5 LoRa app always uses
SF12.

Each step down roughly halves the time on air and costs about 2.5 dB of
sensitivity: SF12 decodes down to about -20 dB SNR, SF10 -15, SF8 -10. Times on
air elsewhere in this file are for SF12.

There are no acknowledgements. "Sent" only means the sender's radio finished
transmitting.

## 3. Heltec V3 firmware

`firmware/LoRa_SimpleChat/` is an Arduino sketch. The Heltec does all the
work; the computer only needs a dumb serial terminal. The firmware draws a
1970s-style VT100 split screen: messages at the top, the line you are typing
at the bottom, black background, bright text.

### Build and flash

One-time setup of `arduino-cli`:

```
A=arduino-cli
$A config init
$A config add board_manager.additional_urls https://espressif.github.io/arduino-esp32/package_esp32_index.json
$A core update-index
$A core install esp32:esp32@3.0.7
$A lib install Heltec_ESP32_LoRa_v3@0.9.2
$A lib install RadioLib@6.6.0
sudo apt install python3-serial
```

**RadioLib must be 6.6.0.** RadioLib 7.x fails to build with this Heltec
library (`no matching function for call to 'SX1262::begin()'`).

Build and flash (close any terminal that has the port open first):

```
cd firmware
B=esp32:esp32:heltec_wifi_lora_32_V3
arduino-cli compile -b $B --output-dir build LoRa_SimpleChat
arduino-cli upload -b $B -p /dev/ttyUSB0 --input-dir build LoRa_SimpleChat
```

To flash on another machine without arduino-cli, use esptool with one of the
files from `build/`:

```
# app only: keeps the nickname and TX power
esptool.py --chip esp32s3 -p /dev/ttyUSB0 -b 921600 write_flash 0x10000 LoRa_SimpleChat.ino.bin
# full 8 MB image: for a Heltec that had other firmware; wipes the settings
esptool.py --chip esp32s3 -p /dev/ttyUSB0 -b 921600 write_flash 0x0 LoRa_SimpleChat.ino.merged.bin
```

### Using it

Connect with `lorachat` (next section) or plain `picocom -b 115200
/dev/ttyUSB0`. Opening the port does not restart the Heltec. It keeps the last
60 messages, so you see what arrived while nobody was connected. The OLED
shows the last 5 messages.

- **Top:** messages, newest at the bottom. Received messages show RSSI and
  SNR; replies show which message they answer (`re #N nick: text`).
- **Divider:** frequency, SF, TX power, duty cycle used in the last hour, last
  RSSI/SNR, counts of received, sent and bad frames, and the current noise
  floor (see [Channel check](#channel-check-before-transmitting)).
- **Bottom:** the typing line and a status bar.

| Input | Does |
|---|---|
| text + Enter | send to the public channel (max 116 characters) |
| `/r N text` | reply to message #N (max 107 characters) |
| `/nick NAME` | nickname, 1-10 printable ASCII (default `heltec`) |
| `/power DBM` | TX power, -9 to 22 dBm (default -9) |
| `/sf N` | spreading factor 7-12, the same on every station (default 12, [details](#spreading-factor)); `/sf` shows it |
| `/time HH:MM` | set the clock by hand |
| `/cca` | channel check before sending: show / `on` / `off` / margin `N` dB ([details](#channel-check-before-transmitting)) |
| `/rxboost` | (V3, V4.2 and RAK4631 firmware) SX1262 boosted receive gain: show / `on` / `off` (default off, kept in flash). Shows `RX Gain ON` or `OFF` as read back from the radio chip; also on the web chat's settings line. Lowered the receiver's own noise by about 1 dB on our Heltec V3 (measured without antenna); no use where outside noise sets the floor |
| `/clear` | clear the message list |
| `/help` | list commands and keys |
| `/exit` | quit the `lorachat` terminal at once (in picocom: Ctrl+A Ctrl+X) |
| Ctrl+L | redraw (also after resizing the terminal) |
| Ctrl+U | clear the typing line |

Nickname, TX power and the channel check setting are kept in flash.
A message is only sent when the channel is clear (see below); the status bar
says what the firmware is waiting for. Bad frames are shown as dim lines:
**CRC error** (frame received but corrupted), **header error**, or **lost
frame** (valid header, rest never arrived).

### Channel check before transmitting

Many LoRa systems share 869.525 MHz and the channels around it (Meshtastic,
MeshCore, Reticulum, LoRaWAN, ...), and a lorachat message takes 1.4-4.4 s on
air at SF12. To avoid talking over other stations, the firmware checks
the channel before every transmission (Heltec and XIAO alike), both for messages typed on the keyboard
and for messages sent by lorachatd.

**The channel counts as busy if any of these is true:**

| Check | Catches |
|---|---|
| 1. Frame arriving | a lorachat/M5 frame whose header has been received but which has not finished yet |
| 2. Signal level (energy) | **any kind of signal** in the 125 kHz receive channel: the instantaneous RSSI is sampled 8 times over 80 ms, and the channel is busy if at least 3 samples are above *noise floor + margin*. Works for every protocol and modulation, as long as the signal is above the noise |
| 3. CAD (channel activity detection) | LoRa at our own settings (SF12, 125 kHz), **also below the noise floor**, which the signal-level check cannot see |

The checks run in this order and stop at the first one that finds the
channel busy. CAD needs about 65 ms. If all three are clear, the message is
sent straight away.

**If the channel is busy,** the firmware keeps receiving, waits a random 1-5 s
and checks again. The random wait stops two stations that waited for the same
frame from transmitting at the same moment afterwards. The status bar shows
what it found and when it tries again, for example:

```
Channel busy: signal -78 dBm, floor -95. Check 2/8 in 3.4 s
Sent, 1.6 s on air, after 1 busy check
```

After 8 busy checks (about 8-40 s) it gives up: the message is not sent,
`Not sent (channel busy 8 times ...): text` appears in the message list, and
the text goes back to the typing line so you can send it again with Enter
(unless you have started typing something new). Only one message waits at a
time; sending another meanwhile shows "Still waiting for a clear channel for
the previous message". The 10 % duty-cycle limit is checked both when you
send and again just before transmitting.

**Adaptive noise floor.** The signal-level check needs to know what "quiet"
is, and that depends on where the radio is: next to a computer the noise can
be 20 dB higher than outdoors. The firmware therefore measures the noise
floor all the time:

- every 300 ms it takes one instantaneous RSSI sample, but only while no
  frame is arriving;
- it keeps the last 100 samples (30 s);
- the noise floor is the 20th percentile of those samples (the level that
  80 % of the samples are above).

The busy threshold is always the current floor + margin, so it follows the
surroundings by itself. A drop (for example carrying the radio from the desk
outdoors) is followed within about 6 s. A rise takes about 24 s, on purpose,
so that a long transmission (Meshtastic traffic, a 4 s SF12 frame) cannot
push the floor up and blind the check. The floor is known 3 s after start;
until then only checks 1 and 3 are used.

The divider line shows the current floor, e.g.
`... rx 3 tx 2 bad 0 floor -95dBm`, with `cca off` added when the check is
switched off.

**`/cca` command:**

| Input | Does |
|---|---|
| `/cca` | show: on/off, margin, noise floor, the RSSI right now, and how many checks found the channel busy since start |
| `/cca on` / `/cca off` | switch the channel check on or off (off = send at once, without checking) |
| `/cca N` | margin in dB above the noise floor, 2-30 (default 6) |

The setting and the margin are kept in flash like the nickname and TX power
(a full erase resets them to on / 6 dB).

**Choosing the margin:** a smaller margin catches weaker signals but may
count noise bursts as busy; a larger one only reacts to stronger signals. 6 dB
works well in normal surroundings. Next to a computer, where the noise floor
is high and jumpy, `/cca 10` avoids false "busy" results.

**Limits:**

- Signals weaker than the noise floor are only detected if they are LoRa at
  SF12/125 kHz (CAD). A weak Meshtastic or MeshCore signal below the noise is
  not seen.
- Like any listen-before-talk, it can't hear a "hidden" station: one that the
  receiving end hears but our radio doesn't. Collisions are rarer, not
  impossible.
- Only our 125 kHz channel around 869.525 MHz is measured (869.4625-869.5875
  MHz). Signals entirely outside it are ignored, which is correct, as they
  don't collide with us.

### Side channel (for programs)

Besides the screen, the firmware has a small machine interface, used by
`lorachat` and `lorachatd`. Host to Heltec, as OSC strings
(`ESC ] ... BEL`):

| String | Does |
|---|---|
| `lc;T=HH:MM:SS` | set the clock |
| `lc;X=1` / `lc;X=0` | machine mode on / off |
| `lc;Q` | ask for a `HI` report now |
| `lc;S=<8 hex or ->;<text as hex>` | send a message (optionally as a reply) |
| `lc;M=1` / `lc;M=0` | live signal meter on for 10 s (renew to keep it running) / off |
| `lc;L=<pre>;<frame as hex>` | send a raw frame (no nick header) with a preamble of `pre` symbols (8 or more, at most 33 s): the long-TX test burst ([section 10](#long-tx-test-and-signal-view)). Goes through the channel check and duty count like a message; the preamble is set back to 20 afterwards |

Heltec to host, as APC strings (`ESC _ lcx;... ESC \`), only in machine mode:

| String | Meaning |
|---|---|
| `HI;nick;power;duty_ms;rx;tx;bad;uptime_s;sf;rxgain` | status, every 10 s (`sf` is missing in older firmware, which is always SF12; `rxgain` = `ON`/`OFF`/`?` read back from the radio chip, only in V3, V4.2 and RAK4631 firmware with `/rxboost`) |
| `RX;rssi;snr;frame as hex` | frame received |
| `TX;airtime_ms;frame as hex` | frame sent |
| `BAD;CRC/HDR/LOST;rssi;len` | damaged or lost frame |
| `ST;text as hex` | status line text |
| `M;rssi;millis` | instantaneous RSSI of the channel, every 20 ms, only while `lc;M=1` is renewed |

`lcx;EXIT` is always sent after `/exit`.

## 4. XIAO ESP32S3 + Wio-SX1262 firmware (XIAO only)

> **This section is only for the Seeed XIAO ESP32S3 & Wio-SX1262 kit.** The
> XIAO has its own sketch, `firmware/LoRa_SimpleChat_XIAO/`, built and flashed
> on its own. Nothing in this section applies to the Heltec, and nothing in
> the Heltec section's build commands applies to the XIAO.

It is the Heltec firmware ported to the XIAO: the same VT100 screen,
[commands](#using-it) and [side channel](#side-channel-for-programs), and the
same on-air format. It talks to the M5 app, the Heltec, lorachat GPS and
lorachatd, and the `lorachat` terminal client works with it unchanged.

This includes the [channel check before every
transmission](#channel-check-before-transmitting) with its adaptive noise
floor and the `/cca` command, which work exactly as on the Heltec. The
differences are only the board-specific ones in the table below.

| | XIAO ESP32S3 + Wio-SX1262 |
|---|---|
| Sketch | `firmware/LoRa_SimpleChat_XIAO/LoRa_SimpleChat_XIAO.ino` |
| Board (FQBN) | `esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default` |
| Serial port | `/dev/ttyACM0` (`303a:1001`, "Espressif USB JTAG/serial debug unit") |
| Libraries | RadioLib 6.6.0 only (no Heltec library) |
| Display | none (the board has no screen) |
| LED | the orange user LED flashes on receive and lights while sending |
| Default nickname / TX power | `xiao` / -9 dBm (change with `/nick`, `/power`, kept in flash) |
| Channel check | on, margin 6 dB (change with `/cca`, kept in flash) |
| Radio pins | NSS 41, DIO1 39, RESET 42, BUSY 40, SCK 7, MISO 8, MOSI 9 |
| Antenna switch | DIO2 (transmit) + GPIO 38 (receive) |
| TCXO | 1.8 V |

The pins are the ones Meshtastic uses for this kit (`seeed_xiao_s3`).

**Fit the antenna** to the U.FL connector on the Wio-SX1262 board before
anything can transmit.

### No BOOT button needed

The tiny BOOT button is hard to press, and impossible on a remote unit. This
firmware never needs it, because it is built with `USBMode=hwcdc`: the
ESP32-S3's built-in USB serial/JTAG interface is used, and esptool can reset
the chip into download mode through it, even while lorachat is running.

- **Don't build it with the default USB mode (TinyUSB).** The board then shows
  up as `seeed-xiao-s3` in `lsusb` (as with the factory and Meshtastic
  firmware), and esptool can no longer reach download mode without BOOT.
- **First flash on a XIAO that runs TinyUSB firmware:** hold BOOT while
  plugging it in, once. After that, never again.
- If the radio fails to start, the firmware repeats `Radio init failed N`
  every 5 s with USB still working, so it can still be reflashed remotely.

### Build and flash

One-time setup as in [section 3](#build-and-flash) (`esp32:esp32@3.0.7` and
`RadioLib@6.6.0`; the Heltec library is not needed). Close any terminal that
has the port open (`lorachat`, picocom), then:

```
cd firmware
B=esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default
arduino-cli compile -b $B --output-dir build-xiao LoRa_SimpleChat_XIAO
arduino-cli upload -b $B -p /dev/ttyACM0 --input-dir build-xiao LoRa_SimpleChat_XIAO
```

With esptool and the files from `build-xiao/`:

```
# first time on a XIAO that had other firmware: erase, then the full image
esptool.py --chip esp32s3 -p /dev/ttyACM0 erase_flash
esptool.py --chip esp32s3 -p /dev/ttyACM0 -b 921600 write_flash 0x0 LoRa_SimpleChat_XIAO.ino.merged.bin
# updates: app only, keeps the nickname and TX power
esptool.py --chip esp32s3 -p /dev/ttyACM0 -b 921600 write_flash 0x10000 LoRa_SimpleChat_XIAO.ino.bin
```

The erase also wipes the saved nickname and TX power: set them again with
`/nick` and `/power` (TX power starts at -9 dBm).

### Using it

```
lorachat /dev/ttyACM0                 # or: picocom -b 115200 /dev/ttyACM0
```

`lorachat` on its own tries `/run/lorachat/tty`, then `/dev/ttyUSB0`, then
`/dev/ttyACM0`, so with a V3 Heltec also plugged in give it the port. For lorachatd with a XIAO, set `LORACHAT_PORT=/dev/ttyACM0`
(how: [section 9](#9-lorachatd-service-web-chat-map-logs), settings). Opening the port does not restart the XIAO.

## 5. Heltec V4.2 firmware (V4.2 only)

> **This section is only for the Heltec WiFi LoRa 32 V4.2** ("V4.2" is printed
> on the board). The V4.2 has its own sketch,
> `firmware/LoRa_SimpleChat_HeltecV4/`, built and flashed on its own. Nothing
> in the V3 section's build commands applies to it. The **V4.3** has a
> different RF front end (KCT8103L) and is **not supported**.

It is the Heltec V3 firmware with the changes the V4.2 hardware needs: the
same VT100 screen, OLED, [commands](#using-it),
[channel check](#channel-check-before-transmitting) and
[side channel](#side-channel-for-programs), and the same on-air format. It
talks to the M5 app, the V3, the XIAO, lorachat GPS and lorachatd.

The radio (SX1262) and its pins are the same as on the V3. The difference is a
**GC1109 RF front end** (power amplifier + receive amplifier) between the
SX1262 and the antenna:

| | Heltec V4.2 |
|---|---|
| Sketch | `firmware/LoRa_SimpleChat_HeltecV4/LoRa_SimpleChat_HeltecV4.ino` |
| Board (FQBN) | `esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=app3M_fat9M_16MB` (arduino-esp32 3.0.7 has no V4 board) |
| Serial port | `/dev/ttyACM0` (`303a:1001`, ESP32-S3 native USB, no CP2102) |
| Libraries | as the V3: Heltec_ESP32_LoRa_v3 0.9.2, RadioLib 6.6.0 |
| Front end | switched on at start: GPIO 7 (power), GPIO 2 (enable), GPIO 46 (full PA), pins as Meshtastic's `heltec_v4` |
| TX power | `/power` sets the **output** at the antenna socket, **2 to 27 dBm** (27 dBm = 500 mW, the limit of the 869.4-869.65 MHz band). The PA adds about 7-11 dB, so the SX1262 is driven lower (gain table measured by Meshtastic) |
| RX levels | the receive amplifier makes the SX1262 read about **19 dB too high**; the firmware subtracts that from every RSSI (frames, meter, noise floor, `/cca`), so levels compare with a V3. `/rxcal` shows it, `/rxcal N` sets it (0-40 dB, kept in flash). SNR needs no correction |
| Default nickname / TX power | `heltec4` / 2 dBm output |

The 19 dB was measured over a two-way path to a V3 station (V4.2 at 2 dBm
heard at -74.3 dBm; the V3 at -9 dBm heard by the V4.2 at -66.3 dBm before
the correction). It relies on the 2 dBm output being right; a V3 and a V4.2
side by side hearing the same frames would give it directly.

### Build and flash

One-time setup as in [section 3](#build-and-flash). Close any terminal that
has the port open (`lorachat`, picocom), then:

```
cd firmware
B=esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=app3M_fat9M_16MB
arduino-cli compile -b $B --output-dir build-v4 LoRa_SimpleChat_HeltecV4
arduino-cli upload -b $B -p /dev/ttyACM0 --input-dir build-v4 LoRa_SimpleChat_HeltecV4
```

No BOOT button is needed: esptool resets the ESP32-S3 into download mode
through its own USB. On a V4.2 that had other firmware (RNode, Meshtastic),
`esptool.py --chip esp32s3 -p /dev/ttyACM0 erase_flash` first.

### Using it

```
lorachat /dev/ttyACM0
```

**Opening the port does not restart the V4.2** (the V3's USB chip does), so a
terminal joins in mid-stream. `lorachat` sends Ctrl+L at start and draws a
clean screen; in picocom press Ctrl+L. The firmware cannot notice the port
being opened itself: the ESP32-S3's USB serial/JTAG has no DTR/RTS status, and
Linux keeps reading the board's output even while no program has the port
open.

## 6. RAK4631 firmware (RAK4631 only)

> **This section is only for the RAKwireless RAK4631** (WisBlock Core, tested on
> a RAK19007 base board). It has a different processor (Nordic nRF52840, not
> ESP32), its own sketch, build tools and flashing method.

It is the Heltec V3 firmware ported to the RAK4631: the same VT100 screen,
[commands](#using-it) (including `/sf` and `/rxboost`), channel check and
[side channel](#side-channel-for-programs), so `lorachat` and lorachatd work
with it unchanged. There is no display support.

| | RAK4631 |
|---|---|
| Sketch | `firmware/LoRa_SimpleChat_RAK4631/LoRa_SimpleChat_RAK4631.ino` |
| Board (FQBN) | `rakwireless:nrf52:WisCoreRAK4631Board` (RAKwireless nRF Boards 0.21.20) |
| Serial port | `/dev/ttyACM0` (`239a:8029`; in the bootloader `239a:0029` or `239a:002a`) |
| Libraries | RadioLib 6.6.0 only |
| LED | the green LED flashes on receive and lights while sending |
| Default nickname / TX power | `rak` / -9 dBm (`/power` -9 to 22; kept in flash) |
| Radio pins | NSS 42, SCK 43, MOSI 44, MISO 45, BUSY 46, DIO1 47, RESET 38 |
| Antenna switch | GPIO 37 HIGH (power), DIO2 (transmit / receive) |
| TCXO | 1.8 V (DIO3) |

**Fit the antenna** before anything can transmit.

### Build and flash

One time: install the board package, RadioLib and Adafruit's flashing tool.

```
U=https://raw.githubusercontent.com/RAKWireless/RAKwireless-Arduino-BSP-Index/main/package_rakwireless_index.json
arduino-cli core install rakwireless:nrf52@0.21.20 --additional-urls $U
arduino-cli lib install --no-deps RadioLib@6.6.0
pipx install adafruit-nrfutil
```

Close any program that has the port open, then:

```
cd firmware
B=rakwireless:nrf52:WisCoreRAK4631Board
arduino-cli compile -b $B --output-dir build-rak LoRa_SimpleChat_RAK4631
adafruit-nrfutil dfu serial -pkg build-rak/LoRa_SimpleChat_RAK4631.ino.zip -p /dev/ttyACM0 -b 115200 --singlebank --touch 1200
```

The board's own bootloader stays in place and the saved settings are kept. If
the firmware ever hangs, a double press on RESET starts the bootloader; then run
the last command without `--touch 1200`. The port may come back under another
number (`/dev/ttyACM1`) after a restart.

## 7. Station G2 firmware (Station G2 only)

> **This section is only for the BQ Station G2** (ESP32-S3 + SX1262 + a power
> amplifier of up to about 35 dBm). Never flash the Heltec V4.2 firmware to it,
> although both boards have the same USB ID (`303a:1001`).

> **The amplifier is on whenever the 9-19 V supply is connected.** Never run a
> transmitting build without a suitable antenna or a 50 ohm load.

It has the same VT100 screen, [commands](#using-it), channel check and
[side channel](#side-channel-for-programs) as the Heltec V4.2 firmware, so
`lorachat` and lorachatd work with it. Differences: no display support, no
`/rxboost`, and **the TX power is fixed when you build it**: `/power` only shows it.

| Build option | Estimated output at the connector |
|---|---|
| (none) | about 11 dBm |
| `-DFIXED_DRIVE_DBM=2` | about 22 dBm |
| `-DFIXED_DRIVE_DBM=7` | about 27 dBm: no margin to the 27 dBm ERP limit of 869.4-869.65 MHz, and over it with an antenna that has gain |
| `-DLORACHAT_RX_ONLY=1` | receive only: the firmware never transmits |

These are estimates (amplifier gain of about 20 dB), not measurements. Values
above 7 do not compile. `-DLORACHAT_SF=8` sets another default spreading factor;
`/sf N` changes it later. Default nickname: `g2`.

### Build and flash

The board has been used with `esp32:esp32@2.0.17` and RadioLib 6.6.0. The sketch
also compiles with 3.0.7, the version for the other boards here, but that build
has not been run on a Station G2.

```
cd firmware
B=esp32:esp32:esp32s3:CDCOnBoot=cdc
D="build.defines=-DFIXED_DRIVE_DBM=2"
P="build.partitions=no_ota"
arduino-cli compile -b $B --build-property "$D" --build-property $P --output-dir build-g2 LoRa_SimpleChat_StationG2
```

The board has no automatic reset, so flashing needs its buttons:

1. Hold **Firmware Download**, press **Restart** once, wait about 5 s until the
   USB port is back, then release.
2. Flash (`boot_app0.bin` is in the ESP32 package, folder `tools/partitions`):

   ```
   cd build-g2
   N=LoRa_SimpleChat_StationG2.ino
   cp ~/.arduino15/packages/esp32/hardware/esp32/*/tools/partitions/boot_app0.bin .
   esptool.py --chip esp32s3 -p /dev/ttyACM0 -b 921600 write_flash --flash_mode dio --flash_freq 80m --flash_size 4MB 0x0 $N.bootloader.bin 0x8000 $N.partitions.bin 0xe000 boot_app0.bin 0x10000 $N.bin
   ```

3. Press **Restart** once.

Nickname, spreading factor and the other settings are kept.

For lorachatd set `LORACHAT_PORT=/dev/ttyACM0` (how:
[section 9](#9-lorachatd-service-web-chat-map-logs), settings).

## 8. lorachat terminal client

`lorachat` is a small Python program (standard library only) that replaces
picocom for the Heltec:

```
sudo ./install.sh          # installs /usr/local/bin/lorachat
lorachat                   # or: lorachat /dev/ttyUSB1
```

- Sends the computer's clock to the Heltec and redraws at your terminal size
  (also after resizing).
- Uses `/run/lorachat/tty` when the lorachatd service is running (so service
  and terminal share the Heltec), otherwise `/dev/ttyUSB0` (Heltec V3), then
  `/dev/ttyACM0` (Heltec V4.2, XIAO, RAK4631, Station G2).
- Quit with **Ctrl+A** then **Ctrl+X**, or type `/exit`.

Non-root users need to be in the `dialout` group.

## 9. lorachatd service: web chat, map, logs

`server/lorachatd.py` turns a machine with a Heltec into an always-on chat
station. It records the open channel and every GPS track even when nobody is
connected, so you are not limited to the Heltec's 60 messages.

```
sudo server/install-server.sh
```

The installer (Debian 13) installs `python3-serial`, `python3-aiohttp` and
`picocom`, copies the service to `/opt/lorachat` and the `lorachat` client to
`/usr/local/bin`, and enables `lorachatd.service`.

| Port | Page |
|---|---|
| 80 | landing page: clock, Chat, Map and Signal log buttons, live Heltec status |
| 8082 | browser chat in terminal style, works well on a phone |
| 8083 | signal log: every received frame of a day with RSSI (with a level bar) and SNR, **newest at the top**, adds new ones every 3 s; summary line (count, RSSI min / median / max, median SNR); day picker; *M5 only / All frames* (other LoRa traffic and damaged frames in grey); long-TX rows read `LTX request` / `LTX burst`; fits a phone screen. Also linked from the chat page's title bar (**Signal log**) |
| 8081 | live map (Leaflet + OpenStreetMap): one coloured track per sender per day (the first in red), day picker, GPX downloads, **Delete track** (asks first; removes that day's position messages from the log and its GPX files, chat messages stay); refreshes every 15 s |

Messages sent from the web page go out under the Heltec's nickname. **There is
no login:** run it on a LAN or VPN only, never open the ports to the internet.

**Behind an https reverse proxy (e.g. a Cloudflare Tunnel + nginx with a
login):** the whole site can sit under one hostname, by path. When a page is
opened over https it uses `/chat/`, `/map/`, `/log/` and `wss://<host>/chat/ws`
instead of `http://host:PORT` (on the LAN, over http, nothing changes). The
proxy must map:

| Path | Backend |
|---|---|
| `/` | port 80 (landing) |
| `/chat/` (websocket `/chat/ws`) | port 8082 |
| `/map/` | port 8081 |
| `/log/` | port 8083 |

nginx example (inside a `server` block with `auth_basic`, plus the usual
`Upgrade`/`Connection` websocket headers):
`location /chat/ { proxy_pass http://<lorachatd-ip>:8082/; }` (the trailing
slash strips the prefix), the same for `/map/` and `/log/`,
`location / { proxy_pass http://<lorachatd-ip>:80/; }`, and
`absolute_redirect off;` so `/chat` redirects to `/chat/` on the public name.
Put the login on the proxy: anyone who gets in can transmit.

**Web chat details:**

- **M5 chat only / All frames** button in the title bar. *M5 chat only* (the
  default) shows only real chat messages: frames with a valid M5 nickname
  header, sent and received. *All frames* also shows, in grey, frames without
  a nickname header (other LoRa traffic that happens to use the same sync word
  0x34, e.g. LoRaWAN) and CRC, header and lost-frame errors. These are not
  given a message number. The choice is remembered per browser; the log on the
  server always keeps everything.
- **Commands:** a line starting with `/` is not sent as a message. It is typed
  into the firmware exactly as in the terminal (`/power 22`, `/nick NAME`,
  `/cca`, `/help`, `/r N text`, `/clear`, `/time HH:MM`), and the firmware's
  reply lines appear in amber in that browser only. `/exit` and `/quit` are
  refused (they would end a terminal session). A line half-typed at that
  moment in a `lorachat` terminal on the same Heltec is lost. Two commands
  belong to lorachatd itself, not the firmware, and work only from the web
  chat: `/longtx [N]`, `/poke`, `/poke on|off|N`, `/ping` and `/pong on|off`
  (below); `/help` lists them too.
- **Settings line** (amber) directly under the button row, above the
  messages, reads `869.525 SF12/125k -- My TX pwr
  -9dBm -- RX Gain OFF -- LTX answer on -- auto poke off -- duty 0.3% -- rx 2 tx 3 bad 0`:
  **My TX pwr** is this Heltec's transmit power, **RX Gain** the boosted receive
  gain (`/rxboost`, V3, V4.2 and RAK4631) as read back from the chip, **LTX answer** the long-TX
  answering switch, **auto poke** the automatic `!poke` interval. It stays
  visible with the meter off.
- **Colours:** what this station transmits is **red**, what it receives is
  **green**; test frames (`!poke`, `/ping`, `!pong`) use dimmer shades of the
  same two. **Amber** is added by this station, not received over the air:
  the RSSI / SNR it measured, "sent, x s on air", command replies, long-TX
  notes and the settings line.
- **No replies to a message:** messages cannot be tapped, and a reply
  reference in a received frame is not shown. Every message may be 116
  characters.
- **Up / Down** in the input line go through the lines sent from this browser
  (messages and commands, the last 50, kept in the browser): Up = earlier,
  Down = later, Down past the newest gives back the line being typed.
- **Typing always goes to the input line:** the page's buttons never take the
  cursor, and a key pressed while the focus is elsewhere (after clicking in
  the chat) moves it back to the input line without losing the key.
- **Waiting for a clear channel:** while the firmware waits (`Channel busy:
  ...`), the Send button stays disabled and the text stays in the box until
  the message has really been sent, or the firmware gives up (`Not sent ...`).
- **Live signal meter** at the top, for aligning a directional antenna. The
  Heltec reads the instantaneous signal level of the 125 kHz channel every
  20 ms (this does not disturb reception) and lorachatd passes each reading
  straight to the page, so it follows within well under 0.1 s:
  - a bar on a fixed scale from -130 to -50 dBm: it rises at once and falls
    back with a 100 ms time constant; a white peak marker holds 1 s, then
    falls; a blue tick marks the noise floor (20th percentile of the last 5 s);
  - below it a comb with one thin line per reading, newest on the right,
    height = level (-50 dBm = 3 cm); green, amber from about -88 dBm, red
    from about -70 dBm. The **Comb** button left of *Autopoke* sets how much
    time it spans: **fast** 5 s (default), **med** 30 s, **slow** 2 min, or
    **off** = stopped, the picture frozen to study it (click again: slow).
    At med and slow each pixel column shows the strongest reading in it, so
    short bursts stay visible. Remembered per browser; the floor figure
    always uses the last 5 s;
  - under it the level and floor as always three digits (`-099 dBm  floor
    -104`) and the **last poke** received: time, nick, packet RSSI and SNR.
  - The meter shows every signal on the channel (LoRaWAN, Meshtastic...);
    LoRa below the noise floor still decodes but barely moves it: for weak
    links the poke's SNR is the better figure.
  - **Meter on / Meter off** button (remembered per browser). The Heltec only
    sends readings while at least one page has the meter on and visible; it
    stops by itself 10 s after the last renewal, so a terminal on the same
    Heltec never gets them.
- **Long-TX test:** lorachatd answers a Cardputer's long-TX request with a
  burst of 5-30 s ([section 10](#long-tx-test-and-signal-view)). Each request
  shows as an amber line with its length, level, the sender's clock offset
  and the result ("burst queued" or why it was refused), and the burst as
  "long TX burst sent, N s on air". The sender's clock usually shows about
  -2 s: that is the request's own time on air (about 1.7 s), not clock drift.
- **Asking another station for a long TX:** `/longtx` (5 s) or `/longtx N`
  (5-30 s) in the web chat sends the same hidden request a Cardputer sends, so
  an identical lorachat station at another location answers with its burst.
  Both stations need the same secret in `/etc/lorachat/longtx.key` (copy the
  file, root only, mode 600). The chat shows "long TX request sent", then
  "long TX burst heard from <nick>" with level and SNR, or "no long TX burst
  heard" 12 s after the burst should have ended; the meter shows the burst
  live. A new request is refused until the last one has had its burst length
  + 20 s. A station never answers its own request (it does not hear itself),
  but every station with the key that hears the request answers it, and two
  stations hearing the same request would most likely transmit at the same
  moment (both bursts overlap at the requester).
- **Long-TX answering switch:** `/longtx answer off` makes this station refuse
  other stations' (and Cardputers') long-TX requests ("LTX is off", logged); `/longtx answer on` answers again (default);
  `/longtx answer` shows it. Kept in `/var/lib/lorachat/settings.json`, shown
  as `LTX answer on/OFF` in the chat status line and on the landing page.
  The **LTX answer on / OFF** button left of *Pings/pokes* shows it too
  (green = on, amber = off) and switches it with a click.
  Use it so that only one of two stations in range answers.
- **Poke:** plain `/poke` sends one `!poke` straight away (the reply also
  shows the automatic setting and when the last poke went out). `/poke on`
  sends one every 5 minutes, `/poke N` every N s (30-3600), `/poke off` stops
  the automatic ones. A poke sent by hand restarts the automatic interval.
  Automatic pokes are off by default; the setting is kept in
  `/var/lib/lorachat/settings.json` over restarts. A poke that could not go
  out (duty limit, channel busy, Heltec away) is tried again after 60 s. The
  other station's page shows it as its "last poke" under the meter: a steady
  test transmitter for aligning an antenna (`/poke 30` while aligning).
- **Ping / pong:** `/ping` sends the chat message `/ping`; every lorachat
  station that hears it (ct154, the laptop server, the Cardputer app) answers
  `!pong` after a random 1-4 s, so several answering stations rarely collide.
  ct154 and the laptop server answer `!pong <rssi> <snr> <pinger>`, e.g.
  `!pong -101 2.25 balcony`: how strongly and how clearly they heard the
  ping (RSSI in whole dB, SNR as measured, in 0.25 dB steps) and whose ping
  it was (idea and code: adingbatponder). The
  Cardputer app answers a plain `!pong`. On the receiving page the RSSI / SNR
  measured for the pong itself follow in amber: one line shows the path in
  both directions. A longer ping, `/ping` + space + anything, is answered too:
  other stations may pad theirs with dots so that ping and answer are on air
  equally long. A station
  answers at most once every 10 s, never its own ping, and not when the duty
  cycle limit is close. `/pong off` stops this station answering, `/pong on`
  switches it back (default on), plain `/pong` shows it; kept in
  `/var/lib/lorachat/settings.json`. The answer comes from lorachatd, not the
  firmware: a Heltec or XIAO without lorachatd (plain terminal only) does not
  answer, and its firmware takes a typed `/ping` as an unknown command.
- **Autopoke off / 5min / 10min / 30min**: the automatic `!poke` interval
  of this station; each click steps off -> 5 -> 10 -> 30 min -> off (same as
  `/poke 300`, `/poke 600`, `/poke 1800`, `/poke off`, button left of *LTX answer*; switching on sends the
  first poke at once). An interval set with `/poke N` shows as e.g. `90s`;
  the next click then switches it off.
- **Pings/pokes shown / hidden** button: `!poke`, `/ping` and `!pong` are
  test frames: dim red (sent) / dim green (received), never numbered, shown
  until this button hides them (any line starting `!pong ` counts too)
  (kept in the browser). The newest received poke is shown under the meter
  either way.
- **Follows the newest line:** the chat stays at the newest line unless you
  scroll up; scrolling back to the bottom (or sending anything) follows again.
- **Updates itself:** the page knows its own version, and lorachatd reports
  the version on disk when the page connects. After an update (and a
  lorachatd restart, which makes every open page reconnect) an old page
  reloads itself. If a browser keeps serving an old copy anyway, the status
  bar says *This page is out of date: close the tab and open it again*. The
  pages are sent with `Cache-Control: no-store`.

Data (kept until you delete it):

```
/var/lib/lorachat/log/YYYY-MM-DD.jsonl        every frame, one JSON object per line
/var/lib/lorachat/gpx/YYYY-MM-DD_<nick>.gpx   one GPX track per sender per day
/var/lib/lorachat/settings.json               poke, pong and LTX answer settings
```

A virtual serial port, `/run/lorachat/tty`, still gives the Heltec's own
terminal screen (`lorachat` uses it automatically).

Settings are environment variables. Put them in a file of their own, because
`install-server.sh` replaces `lorachatd.service` every time it runs. For another
port:

```
sudo mkdir -p /etc/systemd/system/lorachatd.service.d
sudo nano /etc/systemd/system/lorachatd.service.d/local.conf
```

```
[Service]
Environment=LORACHAT_PORT=/dev/ttyACM0
```

```
sudo systemctl daemon-reload
sudo systemctl restart lorachatd
```

The installer never changes that file. If it finds `LORACHAT_` settings written
into the unit itself, it moves them there once.

| Variable | Default |
|---|---|
| `LORACHAT_PORT` | `/dev/ttyUSB0` |
| `LORACHAT_DATA` | `/var/lib/lorachat` |
| `LORACHAT_RUN` | `/run/lorachat` |
| `LORACHAT_HOST` | short hostname (shown on the pages) |
| `LORACHAT_LANDING_PORT` / `LORACHAT_MAP_PORT` / `LORACHAT_CHAT_PORT` | `80` / `8081` / `8082` |

The map page loads Leaflet from cdnjs and tiles from openstreetmap.org, so the
browser needs internet access for the map.

**In a Proxmox LXC:** pass the Heltec in with
`dev0: /dev/ttyUSB0,gid=20,mode=0660` (the container then won't start while
the Heltec is unplugged) and set the container's timezone, or the clock sent
to the Heltec will be UTC.

## 10. lorachat GPS: CardputerZero app

`cardputer/lorachat_gps.py` is a launcher app for the CardputerZero. It drives
the Cap's SX1262 and GPS directly (no other software needed) and draws on the
320x170 LCD.

```
scp -r cardputer user@<cardputer>:lorachat-gps-src
ssh user@<cardputer> lorachat-gps-src/install.sh
```

Then open **lorachat GPS** from the launcher. The first install restarts the
M5 launcher, which closes any open app. `install.sh --remove` removes it
(logs and settings are kept). It uses the Python modules of the stock image
(spidev, gpiod 2, smbus, pyserial, PIL, numpy, evdev).

**Close the M5 LoRa app (and any other LoRa app) first:** only one program can
use the Cap at a time. lorachat GPS refuses to start while the radio is busy.

### Screen

```
CardputerZero lorachat (+) 14      12:13 [###] 57%      <- GPS icon: red no fix, green fix; satellites in view;
                                                            battery, see below
GPS 9 sat 52.52001,13.40502                               <- satellites used in the fix
bcn 11:06 poke 11:08 +22dBm 0.4% rx 3 tx 2                <- last beacon, last poke, power, duty
11:02 <base> hello from the balcony -47dBm                <- received: white
11:03 [walker] on my way                                  <- sent: green
11:05 <bike> pos 52.51234,13.40123 1.2 km away -88dBm     <- received position, distance from you
> type here_                                       9/116
Fn+F/X history  Fn+L/M scroll  Tab pos  /help  Esc x2 quit
```

### Battery gauge and clean shutdown

Top right: a battery icon and the percentage from the Cardputer's fuel gauge
(bq27220). Green above 20 %, amber 9-20 %, red at 8 % and below; an amber
lightning bolt while charging.

`install.sh` also installs **cz-batteryguard**, a small system service for
the whole Cardputer (it runs whether lorachat GPS is open or not). Without it,
an empty battery simply cuts the power with the system running.

| Battery (on battery only) | What happens |
|---|---|
| 8 % (or 3.40 V) | warning: a red line in the chat, and a pop-up for 8 s every minute |
| 5 % (or 3.30 V) | red box "Battery empty - shutting down in NN s", clean shutdown after 60 s |
| charger plugged in during the countdown | shutdown cancelled |

- A level must be seen on 3 readings in a row (1 minute, a reading every
  20 s), so a voltage dip while transmitting cannot trigger it.
- The voltage limits are a backstop: the gauge has to learn a new battery
  over a few charge cycles before its percentage is reliable.
- `poweroff` stops the system and makes the SD card safe, but does not
  disconnect the battery: **slide the power switch off afterwards.**
- While on battery, one line per minute goes to
  `/var/log/cz-batteryguard.csv` (time, percent, volt, mA, status), to see how
  the battery really drains. Messages: `journalctl -u cz-batteryguard`.
- The service writes its state to `/run/cz-batteryguard.json`; lorachat GPS
  reads the warnings from there.
- Remove it: `install.sh --remove-batteryguard` (`--remove` removes only the app).

### Power off app

`install.sh` also adds **Power off** to the M5 launcher (red power symbol).
It asks "Power off?": **Enter** = clean shutdown with `systemctl poweroff`
(every service is stopped in order; the power slider instead is M5's
emergency stop: sync, read-only, power cut), **Esc** = back to the launcher.

The screen shows "Shutting down" for a while, then goes dark: the system
has halted. `poweroff` does not disconnect the battery: **now slide the
switch off**, or the halted board slowly drains the battery flat and the
clock (RTC) loses the time.
Files: `/usr/local/bin/cz-poweroff` + launcher entry `cz-poweroff.desktop`
and icon. Remove it: `install.sh --remove-poweroff`.

### Keys and commands

| Input | Does |
|---|---|
| text + Enter | send (max 116 characters) |
| Tab | send a position beacon now (needs a fix) |
| Fn+F / Fn+X | previous / next sent line (messages and commands, last 50, kept across restarts); past the newest you get back what you were typing |
| Fn+L / Fn+M | scroll the messages up / down a page |
| Fn+K / Fn+N | jump to the oldest / newest message |
| Fn+1 | signal view on / off (also Esc) |
| Fn+Tab | long-TX test with the last length used (default 5 s) |
| Esc twice | quit (radio to sleep, GPS stays powered) |
| Fn+Esc | keyboard lock on / off, for carrying it in a pocket (see below) |
| `/nick NAME` | nickname, shared with the M5 LoRa app (`~/.config/Cap-LoRa-1262/nickname`) |
| `/power DBM` | TX power -9..22 dBm (default 22, as the M5 app) |
| `/beacon on` / `/beacon off` | automatic position beacons |
| `/poke` | send one `!poke` now |
| `/poke on` / `/poke off` / `/poke N` | `!poke` every 5 min (on, the default) or every N s (30-3600) |
| `/ping` | send `/ping`; stations in range answer `!pong` |
| `/pong` / `/pong on` / `/pong off` | answer other stations' `/ping` with `!pong`: show / on (default) / off |
| `/pings on` / `/pings off` | show / hide `!poke`, `/ping`, `!pong` lines in the chat (default on) |
| `/cca` / `/cca on` / `/cca off` / `/cca N` | channel check before sending: show / on / off / margin N dB (2-30, default 6) |
| `/sf N` | spreading factor 7-12, the same on every station ([details](#spreading-factor)) |
| `/longtx` / `/longtx N` | long-TX test: ask ct154 for a 5 s (or N = 5-30 s) burst |
| `/meter` | signal view on / off |
| `/help` | keys and commands |

Settings (power, beacon, poke, channel check, pong, pings) are kept in
`~/.config/lorachat-gps/config.json`, the line history in `history.json` next
to it.

The Fn layer comes from the keyboard's device tree: Fn+F/X/Z/C are the arrow
keys, Fn+L/M page up/down, Fn+K/N home/end, Fn+1..0 F1..F10. The app tracks Fn
itself (held, or tapped up to 3 s before Tab or Esc) for Fn+Tab and Fn+Esc.

### Keyboard lock

In a pocket, pressure on the bottom-right corner presses M, Space and Enter
(they sit next to each other) and sends messages like `mm m  mmm`.
**Fn+Esc** locks the keyboard; Fn+Esc again unlocks it. Nothing else unlocks
it (no timer), and the app always starts unlocked.

- While locked every other key is ignored, including Enter, Tab, Esc twice
  (quit) and Fn+1; a key press only shows "Keyboard LOCKED - Fn+Esc to unlock".
- Beacons, pokes, receiving and logging carry on.
- A large red padlock is shown on the right and the hint bar turns red
  (`KEYBOARD LOCKED - Fn+Esc to unlock`), also in the signal view.

### Channel check

Before every transmission (messages, beacons, pokes, long-TX requests) the app
checks the channel the same way as the Heltec firmware
([section 3](#channel-check-before-transmitting)):

1. a frame arriving or just received: busy;
2. energy: 8 readings 10 ms apart, busy if 3 are more than the margin (6 dB)
   above the noise floor. The floor is the 20th percentile of the last 30 s,
   one reading every 0.3 s while nothing is being received;
3. CAD (channel activity detection) at SF12, which also finds LoRa below the
   noise floor.

Busy: the status line says "channel busy (why), check 2/8 in 3.4 s" and it
tries again after a random 1-5 s, at most 8 times; frames arriving meanwhile
are still received. After 8 busy checks it gives up with a red "not sent"
line, and a typed message goes back into the input line.

A **long-TX request** (Fn+Tab, `/longtx`) retries sooner, after a random
0.5-1.5 s, so it gives up within about 7 s instead of up to 40 s.

Every busy check is written to the day's `.jsonl` log as
`{"kind": "busy", "for": "!poke", "why": "signal -90 dBm, floor -105", "try": 2, "peak": -90.0, "floor": -105.0}`,
and a give-up as `{"kind": "not_sent", "for": ..., "reason": "channel busy 8 times"}`,
so you can see afterwards what kept the channel busy.

### Long-TX test and signal view

For aligning the Cardputer's antenna (or a directional one on it) towards
ct154. **Fn+Tab** or `/longtx [N]` sends a short request; ct154 answers with
one long burst and the Cardputer shows a live signal meter at once:

```
CardputerZero LONG TX 5 s          19:12 [###] 57%
-092 dBm  floor -117  max -091                     <- now, floor, strongest since the request
-130 -120 -110 -100 -90 -80 -70 -60 -50
[##########################|          ]            <- bar, fixed -130..-50 dBm
+30                                                <- comb: the last 5 s, newest on the right,
+20       ||||||||||          ||||||||                drawn from the noise floor: floor - 5 dB
+10       ||||||||||||||||||||||||||||                at the bottom, floor + 35 dB at the top
floor ||||||||||||||||||||||||||||||||                (2 px per dB)
burst from balcony: -091 dBm  SNR 9.8 dB
Esc back to chat   Fn+Tab new request
```

- The meter reads the radio's instantaneous signal level on every pass of the
  radio loop and redraws about 23 times a second. The bar rises at once and
  falls back with a 100 ms time constant; the white marker holds the peak for
  1 s; the blue mark is the noise floor.
- The comb's floor is fixed when the view opens, so a long burst does not
  drag the scale up with it.
- If the channel is busy when you press Fn+Tab, the view is already live
  while the app waits to send the request: the bottom line shows
  "channel busy (signal -90 dBm, floor -105), check 2/8 in 0.9 s", and the
  readout, bar and comb show the level that is blocking it. If it gives up,
  the view says "request not sent (channel busy 8 times)".
- While the view is open the app sends nothing (messages wait in the queue),
  so it cannot talk over the burst.
- It goes back to the chat by itself N + 5 s after the request went out
  (longer while a signal is still above the floor), or with **Esc**. A green
  line in the chat keeps the burst's level and SNR; if nothing came: "long TX:
  no burst received" with the strongest reading.

**Signal view:** **Fn+1** (or `/meter`) opens the same screen headed SIGNAL
without asking for a burst and without a time limit; the bottom line shows the
last frame received (time, dBm, SNR). Fn+1 or Esc goes back. Useful with a
steady source such as `/longtx 30` or another station's pokes.

**The request** is a hidden frame (no `0x80` nick header, so stock M5 apps do
not show it):

```
"LTX" 0x02 | time, u32 big-endian | seconds, u8 (5-30) | code, 8 bytes    (17 bytes)
code = HMAC-SHA256(shared secret, the first 9 bytes), first 8 bytes
```

(`"LTX" 0x01` + time + code, 16 bytes, is the older 5 s form, still accepted.)
lorachatd sends the burst only if:

- the code is right (the secret is in `/etc/lorachat/longtx.key` on the
  station and `~/.config/lorachat-gps/longtx.key` on the Cardputer: 64 hex
  digits, mode 600, the same on both; **never in this repository**);
- the sender's clock is within **2 hours** of the station's (generous on
  purpose: the Cardputer's clock runs free without network or GPS time);
- that exact request was not served before (so a recorded request cannot be
  replayed);
- the last burst ended at least 20 s ago, and the burst would not take the
  hour's airtime over 8 %.

Make a secret on the station and copy it to the Cardputer:

```
umask 077; python3 -c "import os;print(os.urandom(32).hex())" > /etc/lorachat/longtx.key
```

**The burst** is one SF12 frame `"LTXR"` + the station's nick with a preamble
of N / 32.8 ms symbols (5 s = 153, 30 s = 916): a steady LoRa preamble the
whole time, decoded at the end so the Cardputer also gets the packet's RSSI
and SNR. It is sent at the station's normal TX power, after the normal channel
check.

### Poke

The app sends `!poke` every 5 minutes (first one about 15 s after start), with
or without a GPS fix: a short keep-alive / test frame (about 1.5 s on air, 0.5 %
of the duty limit at 5 min). The ct154 web page shows pokes in grey and
shows the level of the last one under its signal meter, so it doubles as a
test transmitter for aligning an antenna: `/poke 30` while aligning, `/poke on`
afterwards. The setting is kept in `~/.config/lorachat-gps/config.json`.
Plain `/poke` sends one straight away (a grey `[nick] !poke` line confirms
it; a poke sent by hand restarts the automatic interval), the same as on
ct154. Automatic pokes are not shown in the app's own chat (only the time of
the last one in the status line: `bcn 14:12 poke 14:15 ...`), but are written
to the log.

### Ping / pong

`/ping` sends the chat message `/ping`. A `/ping` (also a padded one, `/ping ....`)
heard from another station is answered with `!pong` after a random 1-4 s (at most once every 10 s), the
same as ct154 and the laptop server do; `/pong off` stops that, `/pong on`
switches it back (default on). Received pokes, pings and pongs and the ones
this app sends are shown in grey; `/pings off` hides them in the chat,
`/pings on` shows them again (also the earlier ones). Both settings are kept
in `~/.config/lorachat-gps/config.json`.
Stock M5 LoRa apps nearby will show `!poke` as a message.

### Smart beaconing

- With a GPS fix: a beacon every **60 s while moving** (more than 50 m from the
  last beacon, or faster than 5 km/h) and every **10 min while standing
  still**.
- **No fix, no beacons.** Typed chat always works, with or without a fix.
- Beacons count against the 10 % duty cycle like any message; at 60 s
  intervals they use about 4 %.

### Logs

One pair of files per day in `~/lorachat/`:

```
YYYY-MM-DD.gpx     own track (a point every 15 s when moved 10 m, at least every 5 min)
                   + every received position as a waypoint
YYYY-MM-DD.jsonl   every message sent and received, every track point,
                   long-TX requests and bursts, channel-busy checks
                   ("busy") and messages given up ("not_sent")
```

### Radio reset recovery

The radio is checked every 5 s and before each send. If the Cap was reset
under the app (5 V switched off and on, brown-out), the app sets it up again
and says "radio was reset - set up again" instead of failing every send.

### GPS notes

- The Cap's GPS is an **ATGM336H module (CASIC AT6668 chip, firmware
  URANUS6)**: GPS, BeiDou, GLONASS, Galileo and QZSS, NMEA at 115200 baud on
  `/dev/ttyS0`, powered from the Cap's 5 V (`ext_5v_out`).
- It reports `ANTENNA OPEN` when no active antenna is connected.
- No assistance data is loaded (the M5 GPS app doesn't load any either). With
  the 5 V switched off the chip loses its satellite data, so the next start is
  a cold start: about half a minute under open sky, often minutes near
  buildings.
- Measured on the battery gauge (bq27220, 1750 mAh): the Cap with the GPS on
  costs about **52 mA**, roughly 12 % of runtime (about 4 h 15 min without
  it, 3 h 45 min with it; app open, Wi-Fi on). In real use (walking, GPS fix,
  beacons every minute) one battery run lasted about 3 h (charge at the
  start not recorded).
- **On quit, lorachat GPS leaves the 5 V on**: the GPS keeps tracking, so the
  next start has a fix at once. This costs the ~52 mA above until the M5 LoRa
  or GPS app, LXMF Chat, a reboot or the power slider switches it off.

## 11. Position messages

Positions are ordinary chat messages, so the stock M5 LoRa app shows them as
text:

```
!pos LAT,LON a<altitude m> s<satellites> v<speed km/h>
!pos 52.52001,13.40502 a34 s9 v4
```

Latitude and longitude are decimal degrees with 5 decimals (about 1 m); the
`a`, `s` and `v` fields are optional. lorachatd and lorachat GPS recognise
these messages, show them as positions with a map link or distance, and log
them to GPX.

**Privacy:** beacons are sent in clear text at full precision to anyone
listening. Turn them off with `/beacon off` where that matters.

## 12. Notes and quirks

- **TX power:** RadioLib 6.6 limits the SX1262 PA current to 60 mA, which caps
  the output at about 14 dBm whatever power is set. The firmware raises the
  limit to 140 mA (as the M5 app does), so up to 22 dBm is possible. `/power`
  shows the limit read back from the chip. lorachat GPS sets 140 mA too.
- **Desk tests:** at 22 dBm a Cardputer arrives at about -10 dBm a metre away,
  and the SX1262 overloads above about -30 dBm. Keep the radios a few metres
  apart, or use low power, for reliable reception and meaningful RSSI.
- **Flashing:** close every terminal (and stop lorachatd) before flashing;
  esptool cannot open a busy port. Flashing restarts the Heltec.
- **Channel check:** only the Heltec and XIAO firmware check the channel
  before sending. lorachat GPS on the CardputerZero and the stock M5 LoRa app
  transmit at once, also their automatic position beacons.
- **Debug output:** never use the Heltec library's `RADIOLIB()` macro in the
  firmware: it prints to the serial port and corrupts the terminal screen.

## 13. Repository layout

```
firmware/LoRa_SimpleChat/LoRa_SimpleChat.ino   Heltec V3 firmware
firmware/LoRa_SimpleChat_XIAO/                 XIAO ESP32S3 + Wio-SX1262 firmware (XIAO only)
firmware/LoRa_SimpleChat_HeltecV4/             Heltec V4.2 firmware (V4.2 only)
firmware/LoRa_SimpleChat_RAK4631/              RAK4631 firmware (RAK4631 only)
firmware/LoRa_SimpleChat_StationG2/            Station G2 firmware (Station G2 only)
lorachat                                       terminal client (Python)
install.sh                                     installs the terminal client
server/lorachatd.py                            always-on service
server/lorachatd.service                       systemd unit
server/install-server.sh                       service installer (Debian 13)
tests/test_install_conf.sh                     checks that the installer keeps your settings
server/web/                                    landing, chat, map and signal log pages
cardputer/lorachat_gps.py                      CardputerZero app
cardputer/install.sh                           app installer
cardputer/launcher/                            launcher wrapper, entry, icon
cardputer/batteryguard/                        cz-batteryguard service (clean shutdown at 5 %)
cardputer/poweroff/                            Power off launcher app
```

## 14. Licence

This project is released under the MIT License, see [LICENSE](LICENSE).

The packet format and radio settings come from the MIT-licensed
[CardputerZero/Cap-LoRa-1262](https://github.com/CardputerZero/Cap-LoRa-1262);
no source from it is included. The Cardputer keyboard's Sym-layer table comes
from the MIT-licensed [cz-desk-mode](https://github.com/InstantComet/cz-desk-mode).
Libraries needed to build the firmware are installed separately under their
own licences. Details in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## 15. Disclaimer

This software and documentation are provided "as is", without warranty of any
kind (see also the MIT License). You use, build, flash and install anything
from this repository entirely at your own risk.

The author cannot be held responsible for any damage or loss caused by using
it, including but not limited to:

- a Heltec board, CardputerZero, Cap LoRa-1262 or any other device that is
  bricked, damaged or stops working, for example after flashing firmware or
  erasing flash;
- lost data, settings, nicknames or logs;
- damage from transmitting without a suitable antenna connected;
- breaking local radio rules. You are responsible for using frequencies,
  transmit power and duty cycle that are legal where you are.

If you are not sure what a step does, don't run it.
