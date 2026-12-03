# lora-simple-chat

Firmware for a **Heltec WiFi LoRa 32 V3** that talks to the built-in **"LoRa"
chat app on the M5Stack CardputerZero** (Cap LoRa-1262, app version 1.0.4 or
later). You chat from a terminal (`picocom`) on any computer the Heltec is
plugged into.

The M5 app is a plain public group chat: no connection, handshake, addressing
or encryption. Every message is a broadcast that anyone on the same settings
can read.

```
 LoRa simple chat  -  Heltec V3 <-> CardputerZero M5 LoRa  -  nick: balcony
#1   09:09:32 <user> hello from the cardputer
     -48 dBm  SNR 9.5 dB
#2   09:10:05 [balcony] hello back
     ...
-- 869.525 SF12/125k -9dBm -- duty 0.4% -- last -48dBm 9.5dB -- rx 1 tx 1 bad 0 --
> type here
 Enter=send  /help  Ctrl+L=redraw                                         10/116
```

---

## Contents

1. [What you need](#1-what-you-need)
2. [Build and flash the firmware](#2-build-and-flash-the-firmware)
3. [Install the terminal launcher](#3-install-the-terminal-launcher)
4. [Using the chat](#4-using-the-chat)
5. [Radio settings and packet format](#5-radio-settings-and-packet-format)
6. [Notes and quirks](#6-notes-and-quirks)
7. [Licence](#7-licence)

---

## 1. What you need

- Heltec WiFi LoRa 32 V3 (ESP32-S3 + SX1262), with an 868 MHz antenna
- A Linux computer with a USB port (the Heltec shows up as `/dev/ttyUSB0`,
  CP210x `10c4:ea60`)
- For the other end: a CardputerZero with the Cap LoRa-1262 and the M5 "LoRa"
  app **1.0.4 or later** (1.0.1, as shipped on the first images, fails with
  "PI4IO / POL write fail"), region **EU_868**

## 2. Build and flash the firmware

The firmware is an Arduino sketch, built with `arduino-cli`.

One-time setup:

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

Build and flash (only the Heltec plugged in):

```
cd firmware
B=esp32:esp32:heltec_wifi_lora_32_V3
arduino-cli compile -b $B --output-dir build LoRa_SimpleChat
arduino-cli upload -b $B -p /dev/ttyUSB0 LoRa_SimpleChat
```

To flash on another machine without arduino-cli, copy
`build/LoRa_SimpleChat.ino.merged.bin` (a full 8 MB image) and write it with
esptool:

```
esptool.py --chip esp32s3 -p /dev/ttyUSB0 -b 921600 write_flash 0x0 LoRa_SimpleChat.ino.merged.bin
```

The full image also wipes the old settings (nickname, power), so set them
again afterwards.

## 3. Install the terminal launcher

On the computer the Heltec is plugged into:

```
sudo ./install.sh
```

This installs `picocom` (if missing) and `/usr/local/bin/lorachat`. Users
other than root need to be in the `dialout` group.

## 4. Using the chat

```
lorachat              # or: lorachat /dev/ttyUSB1
```

`lorachat` opens the Heltec in picocom. Two seconds later it sends the
computer's clock to the Heltec and redraws the screen at your terminal's
size. Quit with **Ctrl+A** then **Ctrl+X**.

Plain `picocom -b 115200 /dev/ttyUSB0` works too. It doesn't set the clock,
so until the Heltec has been given the time, messages show the time since it
started.

The Heltec does all the work; picocom is only a dumb terminal. The firmware
draws the screen with VT100 codes:

- **Top:** messages, newest at the bottom. Received messages show RSSI and
  SNR. Replies show which message they answer (`re #N nick: text`).
- **Divider:** frequency, SF, TX power, duty cycle used in the last hour, last
  RSSI/SNR, and counts of received, sent and bad frames.
- **Bottom:** the line you are typing and a status bar.

The Heltec keeps the last 60 messages, so when you connect you see what
arrived while nobody was connected. Opening the serial port does not restart
the Heltec. The OLED shows the last 5 messages.

Keys and commands:

| Input | Does |
|---|---|
| text + Enter | send to the public channel (max 116 characters) |
| `/r N text` | reply to message #N (max 107 characters) |
| `/nick NAME` | set the nickname, 1–10 printable ASCII (default `heltec`) |
| `/power DBM` | TX power, -9 to 22 dBm (default -9) |
| `/time HH:MM` | set the clock by hand |
| `/clear` | clear the message list |
| `/help` | list the commands |
| Ctrl+L | redraw (also after resizing the terminal) |
| Ctrl+U | clear the typing line |

The nickname and TX power are kept in flash.

"Bad" frames are shown as dim lines: **CRC error** (frame received but
corrupted), **header error**, or **lost frame** (header received, rest never
arrived).

## 5. Radio settings and packet format

Same as the M5 app's EU_868 region:

| Setting | Value |
|---|---|
| Frequency | 869.525 MHz |
| Bandwidth | 125 kHz |
| Spreading factor | 12 |
| Coding rate | 4/5 |
| Sync word | 0x34 (RadioLib value) |
| Preamble | 20 symbols |
| Header / CRC / IQ | explicit / on / normal |
| Duty cycle | 10 % per hour, enforced by the firmware |

A message takes about 1.4 s (short text) to 4.4 s (full 127-byte frame) on air
at SF12.

Packet:

```
byte 0         0x80 | nickname length
next N bytes   nickname (1-10 printable ASCII)
optional       0x1D + 8 upper-case hex digits = FNV-1a 32-bit hash of the
               text being replied to (the text only, not the nickname)
rest           message text (max 116 bytes, 107 with a reply reference)
```

There are no acknowledgements. "Sent" only means the sender's radio finished
transmitting.

## 6. Notes and quirks

- **TX power:** RadioLib 6.6 limits the SX1262 PA current to 60 mA, which
  caps the output at about 14 dBm whatever power is set. The firmware raises
  the limit to 140 mA (as the M5 app does), so up to 22 dBm is possible.
  `/power` shows the limit read back from the chip.
- **Desk tests:** the Cardputer sends at 22 dBm. At desk distance it arrives
  at around -10 dBm, and the SX1262 overloads above about -30 dBm. Keep the
  two a few metres apart, or use low power, for reliable reception and
  meaningful RSSI.
- **Sharing the radio on the Cardputer:** only one app can use the Cap at a
  time. Close any other LoRa app (for example a Reticulum one) before
  starting the M5 LoRa app.
- **In a Proxmox LXC:** pass the serial device in with
  `dev0: /dev/ttyUSB0,gid=20,mode=0660`. The container then won't start
  while the Heltec is unplugged. Set the container's timezone, or the clock
  sent by `lorachat` will be in UTC.

## 7. Licence

This project is released under the MIT License, see [LICENSE](LICENSE).

The packet format comes from the MIT-licensed
[CardputerZero/Cap-LoRa-1262](https://github.com/CardputerZero/Cap-LoRa-1262);
no source from it is included. The libraries needed to build the firmware are
installed separately under their own licences. Details in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
