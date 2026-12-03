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
