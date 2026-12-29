/*
 * LoRa_SimpleChat_StationG2.ino - BQ Station G2 chat partner for the
 * CardputerZero M5 "LoRa" app (Cap-LoRa-1262 1.0.4) - the same lorachat app +
 * serial (APC) protocol as LoRa_SimpleChat_HeltecV4, ported onto the Station G2
 * board layer. Plain RadioLib, no heltec_unofficial.
 *
 * STATION G2 ONLY. ESP32-S3 + SX1262 + a power amplifier (PA, up to ~35 dBm) that
 * is always in the transmit path and powered whenever the 9-19 V supply is
 * connected. Running from USB as well does NOT switch the PA off.
 * Pins, TCXO, current limit, LNA and PA figures as in the RNode firmware
 * (RNode_Firmware_CE, BOARD_STATION_G2); no code from it is included.
 *   SX1262  NSS 11, DIO1 48, RESET 21, BUSY 47;  SPI SCLK 12, MOSI 13, MISO 14
 *   RF switch: SX1262 DIO2 (no FEM control GPIOs - the PA has no enable pins)
 *   TCXO: 1.8 V on DIO3 (no enable GPIO); RNode adds a 5 ms settle margin
 *   OCP 0x18 = 60 mA; regulator left at the chip reset default (LDO)
 *   LNA ~19 dB in front of the SX1262 -> RSSI offset 19 (/rxcal tunes it)
 *   LEDs: TX GPIO8, RX GPIO9, active HIGH. OLED (I2C SDA5/SCL6) NOT used here.
 *
 * POWER MODEL: the SX1262 drive is FIXED when the firmware is built
 * (FIXED_DRIVE_DBM, default -9 = chip minimum). /power only reports; any power
 * preference stored by other lorachat firmware is ERASED at boot, so a build
 * can never inherit a different drive. DISPLAYED/REPORTED power is the
 * estimated conducted output = drive + PA_GAIN_DB (~20 dB, RNode conduction
 * data; relative steps verified on air, absolute output unmeasured, radiated
 * ERP depends on the attached antenna). Drives above +7 are refused at compile
 * time (the 869.4-869.65 MHz ERP limit).
 *
 * THE BUILDS (choose per build with -D flags):
 *   RX-only: compile with -DLORACHAT_RX_ONLY=1. Every transmit path is compiled
 *            out - radio.transmit() does not exist in the binary (sendRaw, the
 *            lc;S remote send, the lc;L long-TX burst and /power all refuse).
 *   txmin:   no extra flags. TX at the fixed -9 dBm drive (~+11 dBm connector).
 *   tx22:    -DFIXED_DRIVE_DBM=2. ~22 dBm at the connector per the RNode gain
 *            curve, ~5 dB under the 869.4-869.65 MHz 27 dBm ERP ceiling.
 *   Never run a TX build without a rated antenna or 50 ohm dummy load.
 *
 * Build: arduino-esp32 core 2.0.17, RadioLib 6.6.0, FQBN
 * esp32:esp32:esp32s3:CDCOnBoot=cdc, build.partitions=no_ota (4 MB flash layout,
 * also fine on a larger chip).
 * USB is the S3's native CDC: /dev/ttyACM0 (303a:1001). The G2 has NO auto
 * reset - flash via the Firmware Download button sequence.
 *
 * On air (must match the M5 app, EU_868):
 *   869.525 MHz, BW 125 kHz, SF12 (default, /sf N), CR 4/5, sync word 0x34 (RadioLib value),
 *   preamble 20, explicit header, CRC on, normal IQ (RadioLib defaults).
 *   Payload: 0x80|nicklen, nick (1-10 printable ASCII),
 *            optional 0x1D + 8 upper-case hex = FNV-1a 32 of the replied text,
 *            text (max 116 bytes, 107 with a reply reference).
 *
 * Serial (115200) draws a VT100 screen: messages on top, typing at the bottom.
 * Use: picocom -b 115200 /dev/ttyACM0      (quit: Ctrl+A Ctrl+X)
 *
 * Channel check before every transmission (listen before talk), same scheme as
 * the V4: arriving frame / energy above noise floor + margin / CAD; busy = wait
 * a random 1-5 s, up to 8 checks. /cca shows and sets it.
 *
 * Needs (installed separately, not part of this repository):
 *   RadioLib 6.6.0 (MIT, Jan Gromes), arduino-esp32 board package 2.0.17
 *   (LGPL-2.1).
 *
 * The packet format follows lora_chat_protocol.hpp of
 * github.com/CardputerZero/Cap-LoRa-1262 (MIT, (c) 2026 M5Stack CardputerZero
 * Community); see THIRD_PARTY_NOTICES.md. Ported from
 * LoRa_SimpleChat_HeltecV4.ino for this project.
 *
 * Copyright (c) 2026 fotografm. MIT License, see LICENSE.
 */

#include <RadioLib.h>
#include <SPI.h>
#include <Preferences.h>

// ---- radio settings (same as the M5 app, EU_868) ----
#define FREQUENCY        869.525
#define BANDWIDTH        125.0
// Spreading factor: DEFAULT_SF is the BOOT DEFAULT, used when no /sf choice is
// stored in flash (or the stored value is invalid). /sf N changes it at runtime and keeps it
// in flash, as on the Heltec V4. Override the default
// per build with -DLORACHAT_SF=N (7-12). ALL stations must use the same SF to
// hear each other.
#ifndef LORACHAT_SF
#define LORACHAT_SF 12
#endif
#if LORACHAT_SF < 7 || LORACHAT_SF > 12
#error "LORACHAT_SF must be 7..12"
#endif
#define DEFAULT_SF LORACHAT_SF
#define CODING_RATE      5
#define SYNC_WORD        0x34
#define PREAMBLE         20
// SX1262 drive in dBm BEFORE the PA, fixed when the firmware is built; /power only
// reports it. Default -9 (chip minimum), for bring-up. Estimated output:
//   -DFIXED_DRIVE_DBM=2  -> ~22 dBm at the connector
//   -DFIXED_DRIVE_DBM=7  -> ~27 dBm at the connector: no margin to the 500 mW ERP
//      limit of 869.4-869.65 MHz, and over it with an antenna that has gain
// Above +7 is refused. Only a conducted measurement shows the true output.
#ifndef FIXED_DRIVE_DBM
#define FIXED_DRIVE_DBM  -9
#endif
#if FIXED_DRIVE_DBM > 7
#error "FIXED_DRIVE_DBM > 7 would exceed the 27 dBm ERP band limit - not buildable"
#endif

// The PA adds an estimated ~20 dB at the permitted drives (figure from the RNode
// firmware for this board). On-air comparisons against a second station verified
// the RELATIVE drive steps to ~0.5 dB; the ABSOLUTE conducted output remains
// an estimate (~+/-1 dB), and the radiated ERP additionally depends on the
// attached antenna. All displayed power values are the estimated conducted
// output = drive + PA_GAIN_DB, matching how the Heltec sketches report power;
// the -DFIXED_DRIVE_DBM build flag stays the raw SX1262 drive.
#define PA_GAIN_DB 20
#define OUTPUT_DBM (FIXED_DRIVE_DBM + PA_GAIN_DB)
#define DUTY_PERMILLE    100     // 10 % per hour, as the M5 app

// ---- Station G2 board layer ----
#define PIN_NSS      11
#define PIN_DIO1     48
#define PIN_RESET    21
#define PIN_BUSY     47
#define PIN_SCLK     12
#define PIN_MOSI     13
#define PIN_MISO     14
#define TCXO_VOLTAGE 1.8     // TCXO supplied from DIO3
#define OCP_MA       60.0    // SX1262 current limit
#define LED_TX       8       // active HIGH
#define LED_RX       9       // active HIGH
#define RSSI_OFFSET  19      // dB the G2's LNA adds to RSSI readings 
                             // (default; /rxcal changes it)

// ---- channel check before TX ----
#define CCA_SAMPLES      8       // RSSI samples per check, 10 ms apart
#define CCA_MIN_HITS     3       // samples above the threshold that make it busy
#define CCA_MARGIN_DB    6       // default: busy above noise floor + 6 dB (/cca N)
#define CCA_TRIES        8       // checks before giving up
#define CCA_BACKOFF_MIN  1000    // random wait between checks, ms
#define CCA_BACKOFF_MAX  5000
#define FLOOR_N          100     // noise floor window: one sample per 300 ms = 30 s
#define FLOOR_EVERY      300
// live signal meter for the web page (only while the service asks for it)
#define METER_EVERY      20       // ms between instantaneous RSSI samples
#define METER_LEASE      10000    // ms the meter keeps running after the last lc;M=1

// ---- protocol limits (lora_chat_protocol.hpp) ----
static const size_t RADIO_PAYLOAD = 127;
static const size_t MAX_NICK      = 10;
static const size_t MAX_MSG       = 116;
static const size_t REPLY_REF     = 9;
static const size_t MAX_REPLY_MSG = 107;

// ---- radio ----
SX1262 radio = new Module(PIN_NSS, PIN_DIO1, PIN_RESET, PIN_BUSY);

// ---- state ----
Preferences prefs;
String nick = "g2";
const int txPower = FIXED_DRIVE_DBM;   // RAW SX1262 drive dBm, NOT connector output; fixed
int sf = DEFAULT_SF;             // spreading factor, must be the same on every station
volatile bool rxFlag = false;
uint32_t rxCount = 0, txCount = 0, crcCount = 0, lostCount = 0, hdrErrCount = 0;
uint32_t headerSeenAt = 0;        // millis when a valid header was seen, 0 = none
float lastRssi = 0, lastSnr = 0;
bool haveLast = false;
long clockOffset = -1;           // seconds; -1 = show uptime
bool machine = false;            // machine side channel on (set by the lorachat service)
uint32_t meterUntil = 0;         // millis until which meter samples are sent, 0 = off

// channel check
bool ccaOn = true;
int ccaMargin = CCA_MARGIN_DB;
float floorBuf[FLOOR_N];
int floorLen = 0, floorPos = 0;
uint32_t busyCount = 0;          // checks that found the channel busy
struct Pending {                 // a frame waiting for a clear channel
  bool active = false;
  uint8_t buf[127];
  size_t n = 0;
  String text, line;             // line = typing line to restore if it is given up
  bool hasReply = false, fromKeyboard = false;
  uint32_t replyId = 0;
  bool raw = false;              // not a chat message (long-TX burst for antenna tests)
  uint16_t preamble = 0;         // preamble symbols for this frame, 0 = normal (PREAMBLE)
  int tries = 0;
  uint32_t nextTry = 0;
};
Pending pend;

struct Msg {
  uint16_t num;
  uint8_t kind;                  // 0 rx, 1 own, 2 info
  String nick, text;
  bool hasReply;
  uint32_t replyId;
  float rssi, snr;
  uint32_t t;                    // seconds since boot
};

// Helpers sit after struct Msg (Arduino inserts prototypes before the first function).
void ledTx(bool on) { digitalWrite(LED_TX, on ? HIGH : LOW); }
void ledRx(bool on) { digitalWrite(LED_RX, on ? HIGH : LOW); }

// The G2's receive LNA sits in front of the SX1262, so the SX1262 reads every
// level about 19 dB too high (signals and noise floor alike; LORA_LNA_GAIN in
// the RNode board layer - same figure as the Heltec V4's GC1109). All RSSI
// readings go through these two, so frames, meter, noise floor and /cca show
// the level at the antenna socket. SNR needs no correction. /rxcal N changes
// the offset (kept in NVS); recalibrate against a known station, the 19 is the
// RNode default, not a measurement of this board.
int rssiOffset = RSSI_OFFSET;
float rssiNow()    { return radio.getRSSI(false) - rssiOffset; }   // instantaneous
float rssiPacket() { return radio.getRSSI() - rssiOffset; }        // last frame

#define HIST 60
Msg hist[HIST];
int histLen = 0, histHead = 0;   // ring buffer
uint16_t nextNum = 1;

// duty-cycle log
struct TxLog { uint32_t start; uint32_t air; };
#define TXLOG 64
TxLog txlog[TXLOG];
int txlogPos = 0;

// terminal
int rows = 24, cols = 80;
bool screenReady = false;
String input;
String status;
int escState = 0;
String escBuf;
bool lastWasCR = false;

// ---------------------------------------------------------------- helpers

uint32_t fnv1a(const String &s) {
  uint32_t v = 2166136261UL;
  for (size_t i = 0; i < s.length(); i++) { v ^= (uint8_t)s[i]; v *= 16777619UL; }
  return v;
}

String hexOf(const uint8_t *p, size_t n) {
  static const char *hx = "0123456789abcdef";
  String o; o.reserve(n * 2);
  for (size_t i = 0; i < n; i++) { o += hx[p[i] >> 4]; o += hx[p[i] & 15]; }
  return o;
}

int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// Machine side channel for the lorachat service: APC strings (ESC _ ... ESC \),
// which terminals ignore. Only sent after the service has switched it on
// (OSC "lc;X=1"), so a plain picocom on the desktop never sees them.
//   lcx;HI;nick;power;dutyUsedMs;rx;tx;bad;uptime;sf   state
//   lcx;RX;rssi;snr;hexframe                         frame received
//   lcx;TX;airMs;hexframe                            frame sent
//   lcx;BAD;CRC|HDR|LOST;rssi;len                    damaged / lost frame
//   lcx;ST;hextext                                   status bar text
//   lcx;M;rssi;millis                                instantaneous RSSI, every 20 ms,
//                                                    only while the service renews lc;M=1
// Host -> G2 (OSC) also: lc;L=<preamble symbols>;<hex frame>  send a raw frame
// with a long preamble (long-TX test burst; at SF12 one symbol = 32.8 ms, so
// 153 symbols = about 5 s, 916 = 30 s; limit 33 s). Refused in RX-only builds.
void apc(const String &body) {
  if (!machine) return;
  Serial.print("\e_lcx;"); Serial.print(body); Serial.print("\e\\");
}

bool printable(const String &s) {
  for (size_t i = 0; i < s.length(); i++) if (s[i] < 0x20 || s[i] > 0x7e) return false;
  return true;
}

// Make received bytes safe for the terminal: no control codes, valid UTF-8 only.
String sanitize(const uint8_t *p, size_t n) {
  String o;
  size_t i = 0;
  while (i < n) {
    uint8_t c = p[i];
    if (c >= 0x20 && c < 0x7f) { o += (char)c; i++; continue; }
    size_t len = 0; uint32_t cp = 0;
    if ((c & 0xE0) == 0xC0) { len = 2; cp = c & 0x1F; }
    else if ((c & 0xF0) == 0xE0) { len = 3; cp = c & 0x0F; }
    else if ((c & 0xF8) == 0xF0) { len = 4; cp = c & 0x07; }
    bool ok = len && i + len <= n;
    for (size_t k = 1; ok && k < len; k++) {
      if ((p[i + k] & 0xC0) != 0x80) ok = false; else cp = (cp << 6) | (p[i + k] & 0x3F);
    }
    if (ok && cp >= 0xA0 && !(cp >= 0xD800 && cp <= 0xDFFF) && cp <= 0x10FFFF) {
      for (size_t k = 0; k < len; k++) o += (char)p[i + k];
      i += len;
    } else { o += '?'; i++; }
  }
  return o;
}

String clockStr(uint32_t t) {
  long s = (clockOffset >= 0) ? (long)((t + clockOffset) % 86400) : (long)t;
  char b[16];
  snprintf(b, sizeof b, "%02ld:%02ld:%02ld", (s / 3600) % 100, (s / 60) % 60, s % 60);
  return String(b);
}

uint32_t dutyUsedMs() {
  uint32_t now = millis(), used = 0;
  for (int i = 0; i < TXLOG; i++)
    if (txlog[i].air && now - txlog[i].start < 3600000UL) used += txlog[i].air;
  return used;
}

Msg *findNum(uint16_t num) {
  for (int i = 0; i < histLen; i++) {
    Msg &m = hist[(histHead + HIST - 1 - i) % HIST];
    if (m.num == num) return &m;
  }
  return nullptr;
}

Msg *findId(uint32_t id) {
  for (int i = 0; i < histLen; i++) {
    Msg &m = hist[(histHead + HIST - 1 - i) % HIST];
    if (m.kind != 2 && fnv1a(m.text) == id) return &m;
  }
  return nullptr;
}

// ---------------------------------------------------------------- terminal

// 24-bit colours, so the terminal theme can't turn "black" into grey.
// Background is pure black everywhere.
#define GREEN  "\e[0;1;38;2;80;255;80;48;2;0;0;0m"     // own messages, typing line
#define BRIGHT "\e[0;1;38;2;255;255;255;48;2;0;0;0m"   // received messages
#define DIM    "\e[0;38;2;255;200;60;48;2;0;0;0m"      // info, RSSI, divider (amber)
#define REV    "\e[0;1;38;2;0;0;0;48;2;80;255;80m"     // title + status bars

int regionTop()    { return 2; }
int regionBottom() { return rows - 5; }
int dividerRow()   { return rows - 4; }
int inputRow()     { return rows - 3; }   // 3 input lines
int statusRow()    { return rows; }

void at(int r, int c) { Serial.printf("\e[%d;%dH", r, c); }

String pad(String s, int w) {
  if ((int)s.length() > w) s = s.substring(0, w);
  while ((int)s.length() < w) s += ' ';
  return s;
}

// Lines (already wrapped) for one message.
void msgLines(const Msg &m, String *out, int &n, int maxn) {
  n = 0;
  String head, body = m.text, colour;
  if (m.kind == 2) { head = "    "; colour = DIM; }
  else {
    char nb[8]; snprintf(nb, sizeof nb, "#%-3u ", m.num);
    head = String(nb) + clockStr(m.t) + (m.kind == 1 ? " [" + m.nick + "] " : " <" + m.nick + "> ");
    colour = m.kind == 1 ? GREEN : BRIGHT;
  }
  String full = head + body;
  int w = cols - 1;
  int indent = m.kind == 2 ? 4 : 5;
  String ind = pad("", indent);
  size_t pos = 0;
  bool first = true;
  while (pos < full.length() && n < maxn) {
    int room = first ? w : w - indent;
    String piece = full.substring(pos, pos + room);
    if (pos + room < full.length()) {               // break at a space if we can
      int sp = piece.lastIndexOf(' ');
      if (sp > room / 2) piece = piece.substring(0, sp + 1);
    }
    out[n++] = colour + (first ? "" : ind) + piece;
    pos += piece.length();
    first = false;
  }
  if (m.kind != 2 && m.hasReply && n < maxn) {
    Msg *r = findId(m.replyId);
    String rl;
    if (r) rl = "     re #" + String(r->num) + " " + r->nick + ": " + r->text;
    else { char b[24]; snprintf(b, sizeof b, "     re ?%08lX", (unsigned long)m.replyId); rl = b; }
    out[n++] = String(DIM) + pad(rl, w).substring(0, w);
  }
  if (m.kind == 0 && n < maxn) {
    char b[48]; snprintf(b, sizeof b, "     %.0f dBm  SNR %.1f dB", m.rssi, m.snr);
    out[n++] = String(DIM) + b;
  }
}

void placeCursor() {
  int w = cols;
  int p = 2 + input.length();
  int r = inputRow() + p / w, c = p % w + 1;
  if (r > inputRow() + 2) { r = inputRow() + 2; c = w; }
  at(r, c);
  Serial.print(BRIGHT);
}

float noiseFloor();
void drawDivider() {
  char b[200];
  uint32_t used = dutyUsedMs();
  if (haveLast)
    snprintf(b, sizeof b, "-- %.3f SF%d/%dk %ddBm -- duty %.1f%% -- last %.0fdBm %.1fdB -- rx %lu tx %lu bad %lu ",
             FREQUENCY, sf, (int)BANDWIDTH, txPower + PA_GAIN_DB, used / 36000.0, lastRssi, lastSnr,
             (unsigned long)rxCount, (unsigned long)txCount, (unsigned long)(crcCount + lostCount + hdrErrCount));
  else
    snprintf(b, sizeof b, "-- %.3f SF%d/%dk %ddBm -- duty %.1f%% -- rx %lu tx %lu bad %lu ",
             FREQUENCY, sf, (int)BANDWIDTH, txPower + PA_GAIN_DB, used / 36000.0,
             (unsigned long)rxCount, (unsigned long)txCount, (unsigned long)(crcCount + lostCount + hdrErrCount));
  String s(b);
  float nf = noiseFloor();
  if (!isnan(nf)) s += "floor " + String(nf, 0) + "dBm" + (ccaOn ? " " : " cca off ");
  while ((int)s.length() < cols) s += '-';
  at(dividerRow(), 1);
  Serial.print(DIM); Serial.print(s.substring(0, cols));
}

void drawStatus() {
  size_t lim = MAX_MSG;
  String left = status.length() ? status : String("Enter=send  /help  Ctrl+L=redraw");
  String right = String(input.length()) + "/" + String(lim) + " ";
  String s = " " + left;
  int gap = cols - (int)s.length() - (int)right.length();
  while (gap-- > 0) s += ' ';
  s += right;
  at(statusRow(), 1);
  Serial.print(REV); Serial.print(s.substring(0, cols)); Serial.print(GREEN);
}

void drawInput() {
  String full = "> " + input;
  for (int i = 0; i < 3; i++) {
    at(inputRow() + i, 1);
    Serial.print(BRIGHT "\e[2K");
    int a = i * cols;
    if (a < (int)full.length()) Serial.print(full.substring(a, a + cols));
  }
  drawStatus();
  placeCursor();
}

void drawTitle() {
  at(1, 1);
  Serial.print("\e[0;1;38;2;255;40;40;48;2;0;0;0m lorachat ");   // project name, bright red on black
#ifdef LORACHAT_RX_ONLY
  String t = " LoRa simple chat (Station G2, RX-ONLY)  -  nick: " + nick;
#else
  String t = " LoRa simple chat (Station G2)  -  nick: " + nick;
#endif
  Serial.print(REV); Serial.print(pad(t, cols - 10)); Serial.print(GREEN);
}

void appendLines(String *ls, int n) {
  for (int i = 0; i < n; i++) {
    at(regionBottom(), 1);
    Serial.print("\n\r" GREEN "\e[2K");
    Serial.print(ls[i]);
  }
}

void drawFull() {
  Serial.print("\e[0m" GREEN "\e[r\e[2J");
  Serial.printf("\e[%d;%dr", regionTop(), regionBottom());
  drawTitle();
  // replay the newest messages that fit
  int height = regionBottom() - regionTop() + 1;
  int start = 0, count = 0;
  String tmp[12];
  for (int i = 0; i < histLen; i++) {                // count back from newest
    int n; msgLines(hist[(histHead + HIST - 1 - i) % HIST], tmp, n, 12);
    if (count + n > height) break;
    count += n; start = i + 1;
  }
  for (int i = start - 1; i >= 0; i--) {
    int n; msgLines(hist[(histHead + HIST - 1 - i) % HIST], tmp, n, 12);
    appendLines(tmp, n);
  }
  drawDivider();
  drawInput();
  screenReady = true;
}

void querySize() { Serial.print("\e7\e[999;999H\e[6n\e8"); }

// ---------------------------------------------------------------- messages
// (no OLED on this port: the G2's I2C display is not used)

void addMsg(const Msg &src) {
  Msg &m = hist[histHead];
  m = src;
  if (m.kind != 2) m.num = nextNum++;
  histHead = (histHead + 1) % HIST;
  if (histLen < HIST) histLen++;
  if (screenReady) {
    String ls[12]; int n;
    msgLines(m, ls, n, 12);
    appendLines(ls, n);
    drawDivider();
    drawInput();
  }
}

void hello() {
  apc("HI;" + nick + ";" + String(txPower + PA_GAIN_DB) + ";" + String(dutyUsedMs()) + ";" + String(rxCount) + ";" +
      String(txCount) + ";" + String(crcCount + lostCount + hdrErrCount) + ";" + String(millis() / 1000) + ";" + String(sf));
}

void info(const String &s) {
  Msg m; m.kind = 2; m.text = s; m.hasReply = false; m.t = millis() / 1000;
  addMsg(m);
}

void setStatus(const String &s) {
  status = s;
  apc("ST;" + hexOf((const uint8_t *)s.c_str(), s.length()));
  if (screenReady) { drawStatus(); placeCursor(); }
}

// ---------------------------------------------------------------- radio

void rx() { rxFlag = true; }

void startRx() {
  radio.setDio1Action(rx);
  // plain call: the library's RADIOLIB() macro prints to Serial and spoils the screen
  int st = radio.startReceive(RADIOLIB_SX126X_RX_TIMEOUT_INF,
                              RADIOLIB_SX126X_IRQ_RX_DEFAULT | RADIOLIB_SX126X_IRQ_HEADER_VALID,
                              RADIOLIB_SX126X_IRQ_RX_DONE);
  if (st != RADIOLIB_ERR_NONE) setStatus("startReceive failed (" + String(st) + ")");
  headerSeenAt = 0;
}

// Poll the radio for frames that started (valid header) but never completed,
// and for header errors. Neither raises DIO1, so they were invisible before.
void pollRadio() {
  static uint32_t lastPoll = 0;
  if (rxFlag || millis() - lastPoll < 50) return;
  lastPoll = millis();
  uint16_t irq = radio.getIrqStatus();
  if (irq & RADIOLIB_SX126X_IRQ_HEADER_ERR) {
    hdrErrCount++;
    apc("BAD;HDR;;0");
    info("Header error (frame heard, header damaged)");
    startRx();
    return;
  }
  if ((irq & RADIOLIB_SX126X_IRQ_HEADER_VALID) && !(irq & RADIOLIB_SX126X_IRQ_RX_DONE)) {
    if (!headerSeenAt) headerSeenAt = millis() | 1;
    else if (millis() - headerSeenAt > 6000) {   // longest SF12 frame is ~5 s
      lostCount++;
      apc("BAD;LOST;;0");
      info("Lost frame: header received, packet never completed");
      startRx();
    }
  }
}

// Noise floor: 20th percentile of the instantaneous RSSI over the last 30 s,
// sampled only while no frame is arriving, so signals don't pull it up much.
void sampleFloor() {
  static uint32_t last = 0;
  if (millis() - last < FLOOR_EVERY || rxFlag || headerSeenAt) return;
  last = millis();
  floorBuf[floorPos] = rssiNow();
  floorPos = (floorPos + 1) % FLOOR_N;
  if (floorLen < FLOOR_N) floorLen++;
}

// Live signal meter: instantaneous RSSI of our 125 kHz channel every 20 ms, for
// the web page's S-meter. Reading it does not disturb reception. Stops by itself
// when the service stops renewing the lease (page closed, service gone).
void serviceMeter() {
  static uint32_t last = 0;
  if (!meterUntil || !machine) return;
  uint32_t t = millis();
  if ((int32_t)(t - meterUntil) > 0) { meterUntil = 0; return; }
  if (t - last < METER_EVERY) return;
  last = t;
  char b[40];
  snprintf(b, sizeof b, "\e_lcx;M;%.1f;%lu\e\\", rssiNow(), (unsigned long)t);
  Serial.print(b);
}

float noiseFloor() {
  if (floorLen < 10) return NAN;               // not enough samples yet (3 s after start)
  float t[FLOOR_N];
  for (int i = 0; i < floorLen; i++) t[i] = floorBuf[i];
  for (int i = 1; i < floorLen; i++) {         // insertion sort, 100 values at most
    float v = t[i]; int j = i - 1;
    while (j >= 0 && t[j] > v) { t[j + 1] = t[j]; j--; }
    t[j + 1] = v;
  }
  return t[floorLen / 5];
}

// Returns why the channel is busy, or "" if it is clear. When clear, the radio
// is left in standby after CAD, ready to transmit; when busy it is receiving.
String channelBusy() {
  // 1. a frame is arriving right now
  uint16_t irq = radio.getIrqStatus();
  if ((irq & RADIOLIB_SX126X_IRQ_HEADER_VALID) && !(irq & RADIOLIB_SX126X_IRQ_RX_DONE)) return "frame arriving";
  if (rxFlag) return "frame just received";
  // 2. energy: any kind of signal in our 125 kHz channel
  float nf = noiseFloor();
  if (!isnan(nf)) {
    float thr = nf + ccaMargin, peak = -200;
    int hits = 0;
    for (int i = 0; i < CCA_SAMPLES; i++) {
      float r = rssiNow();
      if (r > peak) peak = r;
      if (r > thr) hits++;
      delay(10);
    }
    if (hits >= CCA_MIN_HITS)
      return "signal " + String(peak, 0) + " dBm, floor " + String(nf, 0);
  }
  // 3. CAD: LoRa at our SF/125 kHz, also below the noise floor
  radio.clearDio1Action();                     // CAD uses DIO1 too
  int st = radio.scanChannel();
  rxFlag = false;
  if (st == RADIOLIB_LORA_DETECTED) { startRx(); return "LoRa activity (CAD)"; }
  if (st != RADIOLIB_CHANNEL_FREE) { startRx(); return "CAD failed (" + String(st) + ")"; }
  return "";
}

void handleRx() {
  rxFlag = false;
  size_t len = radio.getPacketLength();
  uint8_t buf[256];
  if (len > sizeof buf) len = sizeof buf;
  int st = radio.readData(buf, len);
  float rssi = rssiPacket(), snr = radio.getSNR();
  startRx();
  if (st == RADIOLIB_ERR_CRC_MISMATCH) {
    crcCount++;
    apc("BAD;CRC;" + String(rssi, 0) + ";" + String(len));
    info("CRC error, " + String(len) + " bytes, " + String(rssi, 0) + " dBm");
    return;
  }
  if (st != RADIOLIB_ERR_NONE || len == 0) return;
  rxCount++; lastRssi = rssi; lastSnr = snr; haveLast = true;
  apc("RX;" + String(rssi, 1) + ";" + String(snr, 2) + ";" + hexOf(buf, len));

  Msg m; m.kind = 0; m.rssi = rssi; m.snr = snr; m.t = millis() / 1000; m.hasReply = false; m.replyId = 0;
  uint8_t marker = buf[0];
  size_t nl = marker & 0x7F;
  bool chat = (marker & 0x80) && nl > 0 && nl <= MAX_NICK && len > 1 + nl;
  if (chat) for (size_t i = 0; i < nl; i++) if (buf[1 + i] < 0x20 || buf[1 + i] > 0x7e) chat = false;
  if (chat) {
    m.nick = "";
    for (size_t i = 0; i < nl; i++) m.nick += (char)buf[1 + i];
    const uint8_t *p = buf + 1 + nl;
    size_t pl = len - 1 - nl;
    if (pl > REPLY_REF && p[0] == 0x1D) {
      bool ok = true; uint32_t id = 0;
      for (size_t i = 1; i < REPLY_REF; i++) {
        char d = p[i];
        if (d >= '0' && d <= '9') id = (id << 4) | (d - '0');
        else if (d >= 'A' && d <= 'F') id = (id << 4) | (d - 'A' + 10);
        else ok = false;
      }
      if (ok) { m.hasReply = true; m.replyId = id; p += REPLY_REF; pl -= REPLY_REF; }
    }
    m.text = sanitize(p, pl);
  } else {
    m.nick = "?";
    m.text = "[no nickname, " + String(len) + " B] " + sanitize(buf, len);
  }
  ledRx(true); delay(30); ledRx(false);
  addMsg(m);
}

void sendText(const String &text, Msg *replyTo, bool fromKeyboard = true);
void sendRaw(const String &text, bool hasReply, uint32_t replyId, bool fromKeyboard);

void sendText(const String &text, Msg *replyTo, bool fromKeyboard) {
  sendRaw(text, replyTo != nullptr, replyTo ? fnv1a(replyTo->text) : 0, fromKeyboard);
}

void sendRaw(const String &text, bool hasReply, uint32_t replyId, bool fromKeyboard) {
#ifdef LORACHAT_RX_ONLY
  (void)hasReply; (void)replyId; (void)fromKeyboard;
  if (text.length()) setStatus("RX-only build: transmit disabled");
  return;
#else
  size_t lim = hasReply ? MAX_REPLY_MSG : MAX_MSG;
  if (!printable(text)) { setStatus("Only printable ASCII can be sent"); return; }
  if (text.length() == 0) return;
  if (text.length() > lim) { setStatus("Too long: " + String(text.length()) + "/" + String(lim)); return; }
  if (text.length() + nick.length() + 1 + (hasReply ? REPLY_REF : 0) > RADIO_PAYLOAD) {
    setStatus("Too long with this nickname"); return;
  }
  uint8_t buf[RADIO_PAYLOAD];
  size_t n = 0;
  buf[n++] = 0x80 | nick.length();
  for (size_t i = 0; i < nick.length(); i++) buf[n++] = nick[i];
  if (hasReply) {
    const char *hx = "0123456789ABCDEF";
    uint32_t id = replyId;
    buf[n++] = 0x1D;
    for (int s = 28; s >= 0; s -= 4) buf[n++] = hx[(id >> s) & 0xF];
  }
  for (size_t i = 0; i < text.length(); i++) buf[n++] = text[i];

  if (!dutyOk(n)) return;
  if (pend.active) { setStatus("Still waiting for a clear channel for the previous message"); return; }
  memcpy(pend.buf, buf, n);
  pend.n = n; pend.text = text; pend.hasReply = hasReply; pend.replyId = replyId;
  pend.fromKeyboard = fromKeyboard; pend.line = fromKeyboard ? input : String("");
  pend.raw = false; pend.preamble = 0;
  pend.tries = 0; pend.nextTry = millis(); pend.active = true;
  if (fromKeyboard) input = "";
  serviceTx();                                 // clear channel: sends at once
#endif
}

bool dutyOk(size_t n) {
  uint32_t air = radio.getTimeOnAir(n) / 1000;
  uint32_t budget = 3600000UL / 1000 * DUTY_PERMILLE;
  uint32_t used = dutyUsedMs();
  if (used + air > budget) {
    setStatus("Duty cycle limit (10%/h): wait, " + String((used + air - budget) / 1000 + 1) + " s of airtime over");
    return false;
  }
  return true;
}

void giveUp(const String &why) {
  pend.active = false;
  if (pend.raw) { info("Long TX not sent (" + why + ")"); setStatus("Long TX not sent: " + why); return; }
  if (pend.fromKeyboard && input.length() == 0) input = pend.line;
  info("Not sent (" + why + "): " + pend.text);
  setStatus("Not sent: " + why);
  if (screenReady) drawInput();
}

// Called from loop(): check the channel when the pending frame is due, then
// send it, or wait a random 1-5 s and try again.
void serviceTx() {
#ifndef LORACHAT_RX_ONLY
  if (!pend.active || (int32_t)(millis() - pend.nextTry) < 0) return;
  if (ccaOn) {
    String why = channelBusy();
    if (why.length()) {
      busyCount++;
      pend.tries++;
      if (pend.tries >= CCA_TRIES) { giveUp("channel busy " + String(CCA_TRIES) + " times (" + why + ")"); return; }
      uint32_t wait = CCA_BACKOFF_MIN + esp_random() % (CCA_BACKOFF_MAX - CCA_BACKOFF_MIN);
      pend.nextTry = millis() + wait;
      setStatus("Channel busy: " + why + ". Check " + String(pend.tries + 1) + "/" + String(CCA_TRIES) +
                " in " + String(wait / 1000.0, 1) + " s");
      if (screenReady) drawInput();
      return;
    }
  }
  transmitPending();
#endif
}

#ifndef LORACHAT_RX_ONLY
// The ONLY call to radio.transmit() in this sketch. The RX-only build compiles
// this function away entirely, so that binary cannot transmit at all.
void transmitPending() {
  pend.active = false;
  if (pend.preamble) radio.setPreambleLength(pend.preamble);   // getTimeOnAir counts it too
  if (!dutyOk(pend.n)) {
    if (pend.preamble) radio.setPreambleLength(PREAMBLE);
    if (pend.fromKeyboard && input.length() == 0) input = pend.line;
    return;
  }
  uint32_t air = radio.getTimeOnAir(pend.n) / 1000;
  setStatus("Sending... " + String(air / 1000.0, 1) + " s on air");
  radio.clearDio1Action();
  ledTx(true);
  uint32_t t0 = millis();
  int st = radio.transmit(pend.buf, pend.n);
  uint32_t dt = millis() - t0;
  ledTx(false);
  if (pend.preamble) radio.setPreambleLength(PREAMBLE);
  startRx();
  if (st != RADIOLIB_ERR_NONE) {
    if (pend.fromKeyboard && input.length() == 0) input = pend.line;
    setStatus("TX failed (" + String(st) + ")");
    return;
  }
  txlog[txlogPos] = {t0, dt};
  txlogPos = (txlogPos + 1) % TXLOG;
  txCount++;
  apc("TX;" + String(dt) + ";" + hexOf(pend.buf, pend.n));
  if (pend.raw) {
    status = "Long TX sent, " + String(dt / 1000.0, 1) + " s on air";
    info(status);
    apc("ST;" + hexOf((const uint8_t *)status.c_str(), status.length()));
    return;
  }
  Msg m; m.kind = 1; m.nick = nick; m.text = pend.text; m.t = t0 / 1000;
  m.hasReply = pend.hasReply; m.replyId = pend.replyId;
  String tries = pend.tries ? ", after " + String(pend.tries) + " busy check" + (pend.tries > 1 ? "s" : "") : "";
  status = "Sent, " + String(dt / 1000.0, 1) + " s on air" + tries;
  apc("ST;" + hexOf((const uint8_t *)status.c_str(), status.length()));
  addMsg(m);
}
#endif

// ---------------------------------------------------------------- commands

void help() {
  info("Type a message and press Enter to send it to the public channel.");
#ifdef LORACHAT_RX_ONLY
  info("RX-ONLY BUILD: every transmit path is disabled.");
#endif
  info("/r N text   reply to message #N");
  info("/nick NAME  set nickname (1-10 printable ASCII), now: " + nick);
  info("/rxcal [N]  RX level correction for the LNA, now " + String(rssiOffset) + " dB");
  info("/power      estimated conducted TX ~" + String(OUTPUT_DBM) + " dBm (SX1262 drive " + String(FIXED_DRIVE_DBM) +
       " + ~20 dB PA, fixed per build; ERP depends on the antenna)");
  info("/sf [N]     show or set the spreading factor 7-12, now: " + String(sf) + " (all stations must use the same)");
  info("/time HH:MM set clock (lorachat sets it from the computer)    /clear  clear messages");
  info("/cca        channel check before TX: show;  /cca on|off;  /cca N  margin N dB above floor");
  info("Ctrl+L redraw (also after resizing)    Ctrl+U clear input line");
  info("/exit       leave lorachat (also /quit; in plain picocom: Ctrl+A then Ctrl+X)");
}

void command(String line) {
  String cmd = line, arg;
  int sp = line.indexOf(' ');
  if (sp > 0) { cmd = line.substring(0, sp); arg = line.substring(sp + 1); arg.trim(); }
  cmd.toLowerCase();                           // /SF 8 = /sf 8
  input = "";
  if (cmd == "/help" || cmd == "/?") { help(); setStatus(""); }
  else if (cmd == "/nick") {
    if (arg.length() < 1 || arg.length() > MAX_NICK || !printable(arg)) { setStatus("Nickname: 1-10 printable ASCII"); return; }
    nick = arg; prefs.putString("nick", nick);
    if (screenReady) drawTitle();
    info("Nickname is now " + nick); setStatus(""); hello();
  }
  else if (cmd == "/power") {
#ifdef LORACHAT_RX_ONLY
    setStatus("RX-only build: transmit disabled");
#else
    // Report only: one drive level per build. Measure the
    // conducted output into a rated load, then rebuild to change it.
    info("Estimated conducted TX ~" + String(OUTPUT_DBM) + " dBm: SX1262 drive " + String(FIXED_DRIVE_DBM) +
         " dBm (fixed per build) + ~20 dB PA. Relative steps verified on air; absolute output"
         " unmeasured; radiated ERP depends on the antenna. Current limit " +
         String(radio.getCurrentLimit(), 0) + " mA. Rebuild to change.");
    setStatus("");
#endif
  }
  else if (cmd == "/rxcal") {
    if (arg.length()) {
      int v = arg.toInt();
      if (v < 0 || v > 40 || (v == 0 && arg != "0")) { setStatus("Use /rxcal or /rxcal N (0-40 dB, default " + String(RSSI_OFFSET) + ")"); return; }
      rssiOffset = v; prefs.putInt("rxcal", v);
      floorLen = 0; floorPos = 0;   // restart the noise floor: old samples used the old offset
    }
    info("RX level correction: readings lowered by " + String(rssiOffset) + " dB (LNA gain; default " + String(RSSI_OFFSET) +
         ", /rxcal N to change)");
    setStatus("");
  }
  else if (cmd == "/sf") {
    if (arg.length() == 0) { info("Spreading factor is SF" + String(sf)); setStatus(""); return; }
    int n = arg.toInt();
    if (String(n) != arg || n < 7 || n > 12) { setStatus("Spreading factor: /sf 7 to /sf 12"); return; }
    if (pend.active) { setStatus("A message is waiting to be sent, try /sf again in a moment"); return; }
    radio.standby();
    int st = radio.setSpreadingFactor(n);      // also sets the low data rate optimisation
    if (st != RADIOLIB_ERR_NONE) {
      radio.setSpreadingFactor(sf);
      startRx();
      setStatus("Spreading factor not changed (" + String(st) + ")"); return;
    }
    sf = n; prefs.putInt("sf", n);
    rxFlag = false;
    startRx();
    info("Spreading factor is now SF" + String(sf) + ". Only stations on SF" + String(sf) + " can hear this one.");
    setStatus(""); hello();
  }
  else if (cmd == "/time") {
    int c = arg.indexOf(':');
    if (c < 1) { setStatus("Use /time HH:MM"); return; }
    setClock(arg.substring(0, c).toInt() % 24, arg.substring(c + 1).toInt() % 60, 0, false); setStatus("");
  }
  else if (cmd == "/cca") {
    if (arg == "on" || arg == "off") { ccaOn = arg == "on"; prefs.putBool("cca", ccaOn); }
    else if (arg.length()) {
      int m = arg.toInt();
      if (m < 2 || m > 30) { setStatus("Use /cca, /cca on, /cca off or /cca N (margin 2-30 dB)"); return; }
      ccaMargin = m; prefs.putInt("ccam", m);
    }
    float nf = noiseFloor();
    info("Channel check " + String(ccaOn ? "ON" : "OFF") + ", margin " + String(ccaMargin) + " dB, floor " +
         (isnan(nf) ? String("not known yet") : String(nf, 1) + " dBm") + ", now " + String(rssiNow(), 1) +
         " dBm, busy checks so far " + String(busyCount));
    setStatus("");
  }
  else if (cmd == "/exit" || cmd == "/quit") {
    // The lorachat terminal program quits on the EXIT message; picocom can't be
    // told to quit, so leave a clean screen and a hint.
    screenReady = false;
    status = "";
    Serial.print("\e[r\e[0m\e[2J\e[H");
    Serial.print("\e_lcx;EXIT\e\\");
    Serial.print("Left lorachat. In plain picocom press Ctrl+A then Ctrl+X.\r\n");
    return;
  }
  else if (cmd == "/clear") {
    histLen = 0; histHead = 0;
    status = ""; drawFull();
  }
  else if (cmd == "/r") {
    int sp2 = arg.indexOf(' ');
    if (sp2 < 1) { setStatus("Use /r N text"); return; }
    Msg *r = findNum(arg.substring(0, sp2).toInt());
    if (!r) { setStatus("No message #" + arg.substring(0, sp2)); return; }
    String t = arg.substring(sp2 + 1);
    input = line;                     // keep the line if sending fails
    sendText(t, r);
  }
  else { setStatus("Unknown command, try /help"); }
  if (screenReady) drawInput();
}

// ---------------------------------------------------------------- keyboard

void setClock(int h, int m, int sec, bool fromPc) {
  long s = h * 3600L + m * 60L + sec;
  clockOffset = (s - (long)(millis() / 1000) % 86400 + 86400) % 86400;
  char b[48];
  snprintf(b, sizeof b, "Clock set %s: %02d:%02d:%02d", fromPc ? "from computer" : "by hand", h, m, sec);
  info(b);
  if (screenReady) drawFull();               // re-stamp the history
}

void oscCommand(const String &s) {
  int h, m, sec;
  if (s == "lc;X=1") { machine = true; hello(); return; }
  if (s == "lc;X=0") { machine = false; meterUntil = 0; return; }
  if (s == "lc;M=1") { meterUntil = millis() + METER_LEASE; if (!meterUntil) meterUntil = 1; return; }
  if (s == "lc;M=0") { meterUntil = 0; return; }
  if (s == "lc;Q") { hello(); return; }
  if (s.startsWith("lc;L=")) {               // lc;L=<preamble>;<hex frame>  long-TX burst (from the service)
#ifdef LORACHAT_RX_ONLY
    setStatus("Long TX refused: RX-only build");
    return;
#else
    int semi = s.indexOf(';', 5);
    if (semi < 0) return;
    long pre = s.substring(5, semi).toInt();
    String hx = s.substring(semi + 1);
    // at most 33 s of preamble at the current SF
    if (pre < 8 || pre > 65535 || pre * (1 << sf) / 125 > 33000 || hx.length() < 2 || hx.length() % 2 || hx.length() / 2 > sizeof pend.buf) { setStatus("Bad long TX request"); return; }
    if (pend.active) { setStatus("Long TX refused: another frame is waiting to be sent"); return; }
    for (size_t i = 0; i < hx.length() / 2; i++) {
      int a = hexVal(hx[2 * i]), b = hexVal(hx[2 * i + 1]);
      if (a < 0 || b < 0) { setStatus("Bad long TX request"); return; }
      pend.buf[i] = a * 16 + b;
    }
    pend.n = hx.length() / 2;
    pend.text = ""; pend.line = ""; pend.hasReply = false; pend.replyId = 0; pend.fromKeyboard = false;
    pend.raw = true; pend.preamble = pre; pend.tries = 0; pend.nextTry = millis(); pend.active = true;
    info("Long TX requested: " + String(pre) + " preamble symbols");
    return;
#endif
  }
  if (s.startsWith("lc;S=")) {               // lc;S=<8 hex reply id or ->;<hex text>  (from the service)
    int semi = s.indexOf(';', 5);
    if (semi < 0) return;
    String rid = s.substring(5, semi), hx = s.substring(semi + 1);
    bool hasReply = rid != "-";
    uint32_t id = 0;
    if (hasReply) {
      if (rid.length() != 8) { setStatus("Bad reply id"); return; }
      for (int i = 0; i < 8; i++) { int v = hexVal(rid[i]); if (v < 0) { setStatus("Bad reply id"); return; } id = (id << 4) | v; }
    }
    if (hx.length() % 2) { setStatus("Bad text"); return; }
    String text;
    for (size_t i = 0; i + 1 < hx.length(); i += 2) {
      int a = hexVal(hx[i]), b = hexVal(hx[i + 1]);
      if (a < 0 || b < 0) { setStatus("Bad text"); return; }
      text += (char)(a * 16 + b);
    }
    sendRaw(text, hasReply, id, false);
    if (screenReady) drawInput();
    return;
  }
  if (s.startsWith("lc;T=") && sscanf(s.c_str() + 5, "%d:%d:%d", &h, &m, &sec) == 3 &&
      h >= 0 && h < 24 && m >= 0 && m < 60 && sec >= 0 && sec < 60)
    setClock(h, m, sec, true);
}

void handleChar(char c) {
  if (escState == 1) { escState = (c == '[') ? 2 : (c == ']') ? 3 : 0; escBuf = ""; return; }
  if (escState == 3 || escState == 4) {      // OSC string, ends with BEL or ESC backslash
    if (c == 0x07 || (escState == 4 && c == '\\')) { escState = 0; oscCommand(escBuf); return; }
    if (c == 0x1B) { escState = 4; return; }
    escState = 3;
    if (escBuf.length() < 300) escBuf += c;
    return;
  }
  if (escState == 2) {
    if ((c >= '0' && c <= '9') || c == ';') { if (escBuf.length() < 16) escBuf += c; return; }
    escState = 0;
    if (c == 'R') {                   // cursor position report = terminal size
      int sc = escBuf.indexOf(';');
      int r = escBuf.substring(0, sc).toInt(), cl = escBuf.substring(sc + 1).toInt();
      if (r >= 10 && cl >= 40 && (r != rows || cl != cols)) { rows = r; cols = cl; drawFull(); }
    }
    return;
  }
  if (c == 0x1B) { escState = 1; return; }

  if (!screenReady) { drawFull(); querySize(); }
  bool wasCR = lastWasCR; lastWasCR = (c == '\r');

  if (c == '\r' || c == '\n') {
    if (c == '\n' && wasCR) return;
    String line = input; line.trim();
    if (line.length() == 0) return;
    status = "";
    if (line[0] == '/') command(line);
    else sendText(line, nullptr);
    if (screenReady) drawInput();
    return;
  }
  if (c == 0x0C) { querySize(); drawFull(); return; }                  // Ctrl+L
  if (c == 0x15) { input = ""; drawInput(); return; }                  // Ctrl+U
  if (c == 0x7F || c == 0x08) {
    if (input.length()) { input.remove(input.length() - 1); drawInput(); }
    return;
  }
  if (c >= 0x20 && c <= 0x7e) {
    size_t lim = input.startsWith("/") ? 200 : MAX_MSG;
    if (input.length() < lim) {
      input += c;
      if (status.length()) { status = ""; drawInput(); }
      else {
        Serial.print(c);              // fast path: just echo
        if ((2 + input.length()) % cols == 0) placeCursor();
        drawStatus(); placeCursor();
      }
    }
  }
}

// ---------------------------------------------------------------- setup / loop

void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(115200);
  prefs.begin("lorachat", false);
  nick = prefs.getString("nick", "g2");
  prefs.remove("power");   // neutralize any drive stored by other lorachat firmware:
                           // the drive is fixed at FIXED_DRIVE_DBM, never inherited
  sf = prefs.getInt("sf", DEFAULT_SF);
  if (sf < 7 || sf > 12) sf = DEFAULT_SF;
  ccaOn = prefs.getBool("cca", true);
  ccaMargin = prefs.getInt("ccam", CCA_MARGIN_DB);
  rssiOffset = prefs.getInt("rxcal", RSSI_OFFSET);

  pinMode(LED_TX, OUTPUT); ledTx(false);
  pinMode(LED_RX, OUTPUT); ledRx(false);

  // Station G2 radio init, mirroring the proven RNode G2 sequence: custom SPI
  // pins, 1.8 V TCXO on DIO3, DIO2 as the RF switch, OCP 60 mA, LDO regulator
  // (the RNode init never sends the regulator-mode opcode, so the chip stays
  // at its reset default).
  SPI.begin(PIN_SCLK, PIN_MISO, PIN_MOSI, PIN_NSS);
  int st = radio.begin(FREQUENCY, BANDWIDTH, sf, CODING_RATE, SYNC_WORD,
                       txPower, PREAMBLE, TCXO_VOLTAGE, true);
  if (st != RADIOLIB_ERR_NONE) {
    // Keep USB serial alive (no tight loop, no reboot loop) so it can still be reflashed.
    while (true) { Serial.printf("Radio init failed %d\r\n", st); delay(5000); }
  }
  int st2 = radio.setDio2AsRfSwitch(true);     // the G2's only TX/RX switch control
  if (st2 != RADIOLIB_ERR_NONE) {
    while (true) { Serial.printf("setDio2AsRfSwitch failed %d\r\n", st2); delay(5000); }
  }
  int st3 = radio.setCurrentLimit(OCP_MA);     // OCP_TUNED 0x18 = 60 mA (RNode G2 value)
  if (st3 != RADIOLIB_ERR_NONE) {
    // Fail safe: without the proven OCP the PA drive conditions are unknown.
    while (true) { Serial.printf("setCurrentLimit failed %d\r\n", st3); delay(5000); }
  }
  startRx();
  drawFull();
  querySize();
#ifdef LORACHAT_RX_ONLY
  info("Ready (Station G2, RX-ONLY build - transmit disabled). 869.525 MHz SF" + String(sf) +
       " BW125 CR4/5 sync 0x34. /help");
#else
  info("Ready (Station G2). 869.525 MHz SF" + String(sf) + " BW125 CR4/5 sync 0x34. TX ~" + String(txPower + PA_GAIN_DB) +
       " dBm conducted (estimated: SX1262 drive " + String(txPower) + " dBm + ~20 dB PA, fixed per build). /help");
#endif
}

void loop() {
  if (rxFlag) handleRx();
  else pollRadio();
  sampleFloor();
  serviceMeter();
  serviceTx();
  while (Serial.available()) handleChar((char)Serial.read());
  static uint32_t lastHello = 0;
  if (machine && millis() - lastHello > 10000) { lastHello = millis(); hello(); }
  static uint32_t lastDiv = 0;
  if (screenReady && millis() - lastDiv > 10000) {   // keep the duty figure fresh
    lastDiv = millis();
    drawDivider(); placeCursor();
  }
}
