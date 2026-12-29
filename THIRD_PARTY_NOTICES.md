# Third-party notices

## Packet format: CardputerZero Cap-LoRa-1262

The on-air chat format (nickname marker byte, optional reply reference with a
32-bit FNV-1a hash, text limits) and the radio settings were taken from
`src/models/lora_chat_protocol.hpp` and `src/lora/cap_lora_1262.hpp` of
<https://github.com/CardputerZero/Cap-LoRa-1262> (version 1.0.4, commit
fac1549), so that this firmware can talk to the M5 "LoRa" app on the
CardputerZero. No source file from that project is included here; the encoder
and decoder in `firmware/LoRa_SimpleChat/LoRa_SimpleChat.ino` were written for
this project. That project's licence, for reference:

```
MIT License

Copyright (c) 2026 M5Stack CardputerZero Community

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Keyboard Sym-layer table: cz-desk-mode

The `SYM_CHAR` table in `cardputer/lorachat_gps.py` (key codes sent by the
CardputerZero keyboard's Sym layer, mapped to characters) was derived from
<https://github.com/InstantComet/cz-desk-mode> (MIT License, InstantComet).
The keyboard code itself was written for the author's cardzero project
(MIT, same author as this project).

## Cardputer hardware details

The Cap's power-on sequence (`ext_5v_out`, then the PI4IOE5V6408 antenna
switch) and the GPS port settings were learned by reading the MIT-licensed
M5 apps <https://github.com/CardputerZero/Cap-LoRa-1262> and
Cap-LoRa-1262-GPS. No source from them is included.

## Station G2 board data

The pin numbers, TCXO voltage, current limit and gain figures in
`firmware/LoRa_SimpleChat_StationG2/` were read from the RNode firmware (Community
Edition, GPL-3.0, <https://github.com/liberatedsystems/RNode_Firmware_CE>). No source
code from it is included.

## Not included, installed separately

These are needed to build the firmware and are covered by their own licences:

| Component | Version | Licence |
|---|---|---|
| Heltec_ESP32_LoRa_v3 (Rop Gonggrijp, "heltec_unofficial") | 0.9.2 | MIT |
| RadioLib (Jan Gromeš) | 6.6.0 | MIT |
| HotButton (Rop Gonggrijp) | as installed with the library above | MIT |
| ESP8266 and ESP32 OLED driver for SSD1306 displays (ThingPulse) | as installed with the library above | MIT |
| arduino-esp32 board package (Espressif) | 3.0.7 | LGPL-2.1 |

The `lorachat` launcher uses `picocom` (GPL-2.0), installed from the
distribution's package archive.

The service and the Cardputer app use these packages from the distribution
(not included): pyserial (BSD-3-Clause), aiohttp (Apache-2.0), Pillow
(MIT-CMU), NumPy (BSD-3-Clause), python-evdev (BSD-3-Clause), spidev (MIT),
libgpiod Python bindings (LGPL-2.1+), smbus (GPL-2.0, from i2c-tools).

The map page loads Leaflet 1.9.4 (BSD-2-Clause) from cdnjs in the browser and
shows map tiles from OpenStreetMap (data (c) OpenStreetMap contributors,
ODbL; attribution shown on the map). Neither is included.

`server/web/textsize.js` comes from the author's pi-mesh-node-full project
(MIT, same author).
