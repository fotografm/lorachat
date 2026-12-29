/*
 * LoRa_SimpleChat_RAK4631.ino - RAKwireless RAK4631 (nRF52840 + SX1262) chat
 * partner for the CardputerZero M5 "LoRa" app (Cap-LoRa-1262 1.0.4).
 * RAK4631 ONLY: a different processor (Nordic, not ESP32), its own build tools.
 *
 * Build with FQBN rakwireless:nrf52:WisCoreRAK4631Board (package 0.21.20).
 * Flash over USB with adafruit-nrfutil; the board's own bootloader stays in
 * place (a double press on RESET always brings it back). The board shows up as
 * /dev/ttyACM0 (239a:8029, in the bootloader 239a:0029).
 * Same chat, commands and side channel as the Heltec V3 version; no screen.
 *
 * Channel check before every transmission (listen before talk). The channel
 * is busy if any of these is true:
 *   1. a frame is arriving (valid header, not finished)
 *   2. energy: the instantaneous RSSI in the 125 kHz channel is above the
 *      noise floor + margin - catches any kind of signal (Meshtastic, MeshCore,
 *      LoRaWAN, FSK, ...), as long as it is above the noise
 *   3. CAD: the SX1262 detects LoRa at our SF/125 kHz, also below the noise
 * Busy: wait a random 1-5 s and check again, up to 8 checks, then give up
 * (the text goes back to the typing line). /cca shows and sets it.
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
 * Needs (installed separately, not part of this repository):
 *   RadioLib 6.6.0 (MIT, Jan Gromes), RAKwireless nRF Boards 0.21.20
 *   (LGPL-2.1, based on the Adafruit nRF52 core).
 *
 * The packet format follows lora_chat_protocol.hpp of
 * github.com/CardputerZero/Cap-LoRa-1262 (MIT, (c) 2026 M5Stack CardputerZero
 * Community); see THIRD_PARTY_NOTICES.md. This file was written for this
 * project.
 *
 * Copyright (c) 2026 fotografm. MIT License, see LICENSE.
 */

#include <SPI.h>
#include <RadioLib.h>
#include <Adafruit_LittleFS.h>
#include <InternalFileSystem.h>

// ---- RAK4631: SX1262 wiring inside the module (RAK datasheet, Meshtastic's rak4631) ----
#define BOARD_NICK  "rak"
#define LORA_NSS    42
#define LORA_SCK    43
#define LORA_MOSI   44
#define LORA_MISO   45
#define LORA_BUSY   46
#define LORA_DIO1   47
#define LORA_RESET  38
#define LORA_POWER  37           // HIGH = antenna switch powered; DIO2 selects TX/RX
#define TCXO_VOLTS  1.8
#define LED_PIN     LED_GREEN    // lit when HIGH
SPIClass loraSpi(NRF_SPIM2, LORA_MISO, LORA_SCK, LORA_MOSI);
SX1262 radio = new Module(LORA_NSS, LORA_DIO1, LORA_RESET, LORA_BUSY, loraSpi);

// ---- radio settings (same as the M5 app, EU_868) ----
#define FREQUENCY        869.525
#define BANDWIDTH        125.0
#define DEFAULT_SF       12      // 7-12; /sf changes it (kept in flash)
#define CODING_RATE      5
#define SYNC_WORD        0x34
#define PREAMBLE         20
#define DEFAULT_POWER    -9      // dBm, low for desk tests; /power changes it
#define DUTY_PERMILLE    100     // 10 % per hour, as the M5 app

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

// ---- state ----
// Settings: "key=value" lines in one small file in the nRF52's internal flash
// (the ESP32 versions use Preferences). A new file is written next to the old one
// and then renamed over it, so a power cut leaves the old or the new settings.
struct Settings {
  String data;
  bool begin() {
    using namespace Adafruit_LittleFS_Namespace;
    if (!InternalFS.begin()) return false;
    File f(InternalFS);
    if (!f.open("/lorachat.cfg", FILE_O_READ)) return true;       // first start
    int c;
    while (data.length() < 400 && (c = f.read()) >= 0) data += (char)c;
    f.close();
    return true;
  }
  int find(const String &k) {
    String key = "\n" + k + "=";
    int i = ("\n" + data).indexOf(key);
    return i < 0 ? -1 : i + (int)key.length() - 1;
  }
  String getString(const char *k, const String &def) {
    int i = find(k);
    return i < 0 ? def : data.substring(i, data.indexOf('\n', i));
  }
  int getInt(const char *k, int def) { String v = getString(k, ""); return v.length() ? v.toInt() : def; }
  bool getBool(const char *k, bool def) { return getInt(k, def) != 0; }
  void putInt(const char *k, int v) { putString(k, String(v)); }
  void putBool(const char *k, bool v) { putInt(k, v); }
  void putString(const char *k, const String &v) {
    using namespace Adafruit_LittleFS_Namespace;
    if (find(k) >= 0 && getString(k, "") == v) return;            // unchanged: spare the flash
    int i = find(k);
    if (i >= 0) {
      int start = i - (int)strlen(k) - 1;
      data.remove(start, data.indexOf('\n', i) + 1 - start);
    }
    data += String(k) + "=" + v + "\n";
    InternalFS.remove("/lorachat.new");                           // open() appends
    File f(InternalFS);
    if (!f.open("/lorachat.new", FILE_O_WRITE)) return;
    size_t n = f.write((const uint8_t *)data.c_str(), data.length());
    f.close();
    if (n == data.length()) InternalFS.rename("/lorachat.new", "/lorachat.cfg");
  }
};
Settings prefs;
String nick = BOARD_NICK;
int txPower = DEFAULT_POWER;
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
bool rxBoost = false;            // SX1262 boosted RX gain (/rxboost), chip default is off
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

// ---------------------------------------------------------------- board

void boardLed(int pct) { digitalWrite(LED_PIN, pct ? HIGH : LOW); }
void boardSetup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT); boardLed(0);
  pinMode(LORA_POWER, OUTPUT); digitalWrite(LORA_POWER, HIGH);
  delay(10);
  loraSpi.begin();
}

// True random numbers from the nRF52840's own generator (Bluetooth is not used).
uint32_t boardRandom() {
  uint32_t v = 0;
  NRF_RNG->CONFIG = 1;                         // bias correction
  NRF_RNG->TASKS_START = 1;
  for (int i = 0; i < 4; i++) {
    NRF_RNG->EVENTS_VALRDY = 0;
    while (!NRF_RNG->EVENTS_VALRDY) {}
    v = (v << 8) | (NRF_RNG->VALUE & 0xFF);
  }
  NRF_RNG->TASKS_STOP = 1;
  return v;
}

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
//   lcx;HI;nick;power;dutyUsedMs;rx;tx;bad;uptime;sf;rxgain   state (rxgain: ON|OFF|?
//                                                    read back from the radio chip)
//   lcx;RX;rssi;snr;hexframe                         frame received
//   lcx;TX;airMs;hexframe                            frame sent
//   lcx;BAD;CRC|HDR|LOST;rssi;len                    damaged / lost frame
//   lcx;ST;hextext                                   status bar text
//   lcx;M;rssi;millis                                instantaneous RSSI, every 20 ms,
//                                                    only while the service renews lc;M=1
// Host -> board (OSC) also: lc;L=<preamble symbols>;<hex frame>  send a raw frame
// with a long preamble (long-TX test burst; at SF12 one symbol = 32.8 ms, so
// 153 symbols = about 5 s, 916 = 30 s; limit 33 s)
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
             FREQUENCY, sf, (int)BANDWIDTH, txPower, used / 36000.0, lastRssi, lastSnr,
             (unsigned long)rxCount, (unsigned long)txCount, (unsigned long)(crcCount + lostCount + hdrErrCount));
  else
    snprintf(b, sizeof b, "-- %.3f SF%d/%dk %ddBm -- duty %.1f%% -- rx %lu tx %lu bad %lu ",
             FREQUENCY, sf, (int)BANDWIDTH, txPower, used / 36000.0,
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
  String t = " LoRa simple chat  -  nick: " + nick;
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

// Boosted RX gain as the SX1262 itself has it: register 0x08AC, 0x96 = boosted,
// 0x94 = normal (power saving). RadioLib only writes it and never checks, and keeps
// readRegister() protected, hence the derived struct.
struct RegReader : SX1262 {
  static int16_t read(SX1262 &r, uint16_t addr, uint8_t *v) { return (r.*(&RegReader::readRegister))(addr, v, 1); }
};

String rxGainText(uint8_t *raw = nullptr) {
  uint8_t v = 0;
  int16_t st = RegReader::read(radio, RADIOLIB_SX126X_REG_RX_GAIN, &v);
  if (raw) *raw = v;
  if (st != RADIOLIB_ERR_NONE) return "?";
  return v == RADIOLIB_SX126X_RX_GAIN_BOOSTED ? "ON" : v == RADIOLIB_SX126X_RX_GAIN_POWER_SAVING ? "OFF" : "?";
}

void hello() {
  apc("HI;" + nick + ";" + String(txPower) + ";" + String(dutyUsedMs()) + ";" + String(rxCount) + ";" +
      String(txCount) + ";" + String(crcCount + lostCount + hdrErrCount) + ";" + String(millis() / 1000) + ";" + String(sf) + ";" + rxGainText());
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
  floorBuf[floorPos] = radio.getRSSI(false);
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
  snprintf(b, sizeof b, "\e_lcx;M;%.1f;%lu\e\\", radio.getRSSI(false), (unsigned long)t);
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
      float r = radio.getRSSI(false);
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
  float rssi = radio.getRSSI(), snr = radio.getSNR();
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
  boardLed(20); delay(30); boardLed(0);
  addMsg(m);
}

void sendText(const String &text, Msg *replyTo, bool fromKeyboard = true);
void sendRaw(const String &text, bool hasReply, uint32_t replyId, bool fromKeyboard);

void sendText(const String &text, Msg *replyTo, bool fromKeyboard) {
  sendRaw(text, replyTo != nullptr, replyTo ? fnv1a(replyTo->text) : 0, fromKeyboard);
}

void sendRaw(const String &text, bool hasReply, uint32_t replyId, bool fromKeyboard) {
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
  if (!pend.active || (int32_t)(millis() - pend.nextTry) < 0) return;
  if (ccaOn) {
    String why = channelBusy();
    if (why.length()) {
      busyCount++;
      pend.tries++;
      if (pend.tries >= CCA_TRIES) { giveUp("channel busy " + String(CCA_TRIES) + " times (" + why + ")"); return; }
      uint32_t wait = CCA_BACKOFF_MIN + boardRandom() % (CCA_BACKOFF_MAX - CCA_BACKOFF_MIN);
      pend.nextTry = millis() + wait;
      setStatus("Channel busy: " + why + ". Check " + String(pend.tries + 1) + "/" + String(CCA_TRIES) +
                " in " + String(wait / 1000.0, 1) + " s");
      if (screenReady) drawInput();
      return;
    }
  }
  transmitPending();
}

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
  boardLed(50);
  uint32_t t0 = millis();
  int st = radio.transmit(pend.buf, pend.n);
  uint32_t dt = millis() - t0;
  boardLed(0);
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

// ---------------------------------------------------------------- commands

void help() {
  info("Type a message and press Enter to send it to the public channel.");
  info("/r N text   reply to message #N");
  info("/nick NAME  set nickname (1-10 printable ASCII), now: " + nick);
  info("/power DBM  TX power -9..22, now: " + String(txPower) + " dBm");
  info("/sf [N]     show or set the spreading factor 7-12, now: " + String(sf) + " (all stations must use the same)");
  info("/time HH:MM set clock (lorachat sets it from the computer)    /clear  clear messages");
  info("/cca        channel check before TX: show;  /cca on|off;  /cca N  margin N dB above floor");
  info("/rxboost    boosted receive gain: show;  /rxboost on|off");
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
    int p = arg.toInt();
    if (arg.length() == 0 || p < -9 || p > 22) { setStatus("Power: -9..22 dBm"); return; }
    if (radio.setOutputPower(p) != RADIOLIB_ERR_NONE) { setStatus("setOutputPower failed"); return; }
    txPower = p; prefs.putInt("power", p);
    startRx();
    info("TX power " + String(p) + " dBm (current limit " + String(radio.getCurrentLimit(), 0) + " mA)"); setStatus(""); hello();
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
  else if (cmd == "/rxboost") {
    if (arg == "on" || arg == "off") {
      bool want = arg == "on";
      radio.standby();                     // the new gain is used from the next receive start
      int st = radio.setRxBoostedGainMode(want);
      startRx();
      if (st != RADIOLIB_ERR_NONE || rxGainText() != (want ? "ON" : "OFF")) {
        setStatus("RX Gain not changed, the radio reports " + rxGainText()); hello(); return;
      }
      rxBoost = want; prefs.putBool("rxboost", rxBoost);
    }
    else if (arg.length()) { setStatus("Use /rxboost, /rxboost on or /rxboost off"); return; }
    uint8_t raw;
    String g = rxGainText(&raw);           // what the chip has, not what we asked for
    info("RX Gain " + (g == "?" ? "unknown, the radio reports 0x" + String(raw, HEX) : g)); setStatus(""); hello();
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
         (isnan(nf) ? String("not known yet") : String(nf, 1) + " dBm") + ", now " + String(radio.getRSSI(false), 1) +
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

void chatSetup() {
  boardSetup();
  prefs.begin();
  nick = prefs.getString("nick", BOARD_NICK);
  txPower = prefs.getInt("power", DEFAULT_POWER);
  sf = prefs.getInt("sf", DEFAULT_SF);
  if (sf < 7 || sf > 12) sf = DEFAULT_SF;
  ccaOn = prefs.getBool("cca", true);
  ccaMargin = prefs.getInt("ccam", CCA_MARGIN_DB);
  rxBoost = prefs.getBool("rxboost", false);

  int st = radio.begin(FREQUENCY, BANDWIDTH, sf, CODING_RATE, SYNC_WORD, txPower, PREAMBLE, TCXO_VOLTS);
  if (st != RADIOLIB_ERR_NONE) {
    // Keep USB serial alive (no reboot loop) so it can still be reflashed remotely.
    while (true) { Serial.printf("Radio init failed %d\r\n", st); delay(5000); }
  }
  // RadioLib 6.6 begin() sets the PA current limit (OCP) to 60 mA, which caps the
  // output at about 14 dBm. 140 mA (same as the M5 app) allows the full 22 dBm.
  radio.setCurrentLimit(140.0);
  // begin() resets the chip to normal gain, so only "on" needs setting
  if (rxBoost && radio.setRxBoostedGainMode(true) != RADIOLIB_ERR_NONE) {
    rxBoost = false;
    Serial.print("setRxBoostedGainMode failed\r\n");
  }
  startRx();
  drawFull();
  querySize();
  info("Ready. 869.525 MHz SF" + String(sf) + " BW125 CR4/5 sync 0x34. Type /help for commands.");
}

void chatLoop() {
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

// The core runs setup() and loop() with only 4 KB of stack, too tight for the
// message and screen buffers, so the chat gets its own task with 16 KB.
void chatTask(void *) {
  chatSetup();
  while (true) {
    chatLoop();
    delay(1);                                  // also sends waiting USB output
  }
}

void setup() { xTaskCreate(chatTask, "chat", 4096, NULL, TASK_PRIO_LOW, NULL); }
void loop() { suspendLoop(); }
