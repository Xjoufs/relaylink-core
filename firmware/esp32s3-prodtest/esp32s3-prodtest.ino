/*
 * ESP32-S3 产测台 —— 一块板子 5 秒判 PASS/FAIL
 *
 * 接线（与调试台相同，PCB2 或用夹具顶针）
 *   H1-1 VCC → 3V3
 *   H1-2 GND → GND
 *   H1-3 SCL → IO9
 *   H1-4 SDA → IO8
 *
 * 串口 115200（走 UART0 = CH340 那个口）
 *   t   测一块：读证书 → 取序列号 → 对固定挑战签名 → 打印 CERT_* / SIG_*
 *   i   打印本机信息
 *   h   帮助
 *
 * 判定不在这块板子上做：签名是否有效，要用证书里的公钥验，
 * 由电脑端 Tools/prodtest.py 完成（它同时写 CSV 出厂档案）。
 * 这样固件里不用塞 ECDSA 验签，坏板子和好板子一样能测。
 */

#include <Wire.h>

static const uint8_t  ADDR     = 0x10;
static const int      PIN_SDA  = 8;
static const int      PIN_SCL  = 9;
static const uint32_t I2C_HZ   = 100000;   // 这颗芯片不需要更快

// 固定挑战：产测只关心"能不能签、签得对不对"，不关心签什么
static const uint8_t CHALLENGE[32] = {
  0x57, 0x4C, 0x4F, 0x43, 0x2D, 0x50, 0x52, 0x4F,
  0x44, 0x54, 0x45, 0x53, 0x54, 0x2D, 0x43, 0x48,
  0x41, 0x4C, 0x4C, 0x45, 0x4E, 0x47, 0x45, 0x2D,
  0x30, 0x30, 0x30, 0x30, 0x30, 0x30, 0x30, 0x31
};

// ---------------------------------------------------------------- 基础读写

static uint32_t settleFor(uint8_t reg) {
  if (reg >= 0x30 && reg <= 0x35) return 10000;   // 证书区，慢
  if (reg == 0x4E)                return 1000;
  return 800;
}

static bool attemptRead(uint8_t reg, uint8_t *out, size_t want);

// 整笔重试：写寄存器 → 等 → 读。计算期间芯片会 NAK，必须从头再发一次地址。
static bool readRegSlow(uint8_t reg, uint8_t *out, size_t want) {
  for (int attempt = 0; attempt < 200; ++attempt) {
    if (attemptRead(reg, out, want)) return true;
    delay(2);
  }
  return false;
}

static bool attemptRead(uint8_t reg, uint8_t *out, size_t want) {
  Wire.beginTransmission(ADDR);
  Wire.write(reg);
  if (Wire.endTransmission(true) != 0) return false;
  delayMicroseconds(settleFor(reg));

  size_t got = 0;
  while (got < want) {
    size_t chunk = want - got;
    if (chunk > 32) chunk = 32;
    if (Wire.requestFrom(ADDR, (uint8_t)chunk, (uint8_t)true) != chunk) return false;
    while (Wire.available() && got < want) out[got++] = (uint8_t)Wire.read();
  }
  return true;
}

static bool writeRegSlow(uint8_t reg, const uint8_t *data, size_t len) {
  Wire.beginTransmission(ADDR);
  Wire.write(reg);
  for (size_t i = 0; i < len; ++i) Wire.write(data[i]);
  return Wire.endTransmission(true) == 0;
}

// 芯片睡着时前 1~3 笔事务会被吃掉，所以"在不在"要连着问几次才算数
static bool present() {
  for (int attempt = 0; attempt < 8; ++attempt) {
    Wire.beginTransmission(ADDR);
    if (Wire.endTransmission(true) == 0) return true;
    delay(10);
  }
  return false;
}

// ---------------------------------------------------------------- 三个步骤

// 读证书：0x30 给长度，0x31 起每 128 字节一页
static bool readCertificate(uint8_t *buf, size_t cap, size_t *len) {
  uint8_t head[2] = {0, 0};
  if (!readRegSlow(0x30, head, 2)) { Serial.println("CERT_ERR length"); return false; }
  size_t total = ((size_t)head[0] << 8) | head[1];
  if (total < 600 || total > 700) {
    Serial.printf("CERT_ERR declared=%u\n", (unsigned)total);
    return false;
  }
  if (total > cap) { Serial.println("CERT_ERR buffer"); return false; }

  size_t done = 0;
  uint8_t page = 0;
  while (done < total) {
    size_t want = total - done;
    if (want > 128) want = 128;
    if (!readRegSlow((uint8_t)(0x31 + page), buf + done, want)) {
      Serial.printf("CERT_ERR page=%u at=%u\n", page, (unsigned)done);
      return false;
    }
    done += want;
    ++page;
  }
  *len = total;
  return true;
}

// 签名：一次完整的挑战-应答，全部步骤都要成功
static bool signChallenge(uint8_t out[64]) {
  uint8_t selfTest = 0, err = 0;
  if (!readRegSlow(0x40, &selfTest, 1)) { Serial.println("SIGN_ERR selftest"); return false; }
  Serial.printf("SELFTEST 0x40=%02X %s\n", selfTest,
                (selfTest & 0xC0) == 0xC0 ? "OK" : "BAD");

  readRegSlow(0x05, &err, 1);                       // 清错误

  if (!writeRegSlow(0x21, CHALLENGE, 32)) { Serial.println("SIGN_ERR challenge"); return false; }

  uint8_t clen[2] = {0, 0};
  if (!readRegSlow(0x20, clen, 2)) { Serial.println("SIGN_ERR challenge-len"); return false; }
  uint16_t cl = ((uint16_t)clen[0] << 8) | clen[1];
  Serial.printf("CHALLENGE_LEN %u\n", (unsigned)cl);
  if (cl != 32) { Serial.println("SIGN_ERR challenge-rejected"); return false; }

  uint8_t cmd = 0x01;
  if (!writeRegSlow(0x10, &cmd, 1)) { Serial.println("SIGN_ERR start"); return false; }

  // 0x00 与 0xC0 都表示还在算，0x10 才是完成；最多等 60 × 20ms
  uint8_t status = 0;
  bool ok = false;
  for (int i = 0; i < 60; ++i) {
    delay(20);
    if (!readRegSlow(0x10, &status, 1)) continue;
    if (status == 0x10) { ok = true; break; }
  }
  Serial.printf("STATUS final=%02X tries=%d\n", status, ok ? 1 : 0);
  if (!ok) { Serial.println("SIGN_ERR timeout"); return false; }

  uint8_t rlen[2] = {0, 0};
  if (!readRegSlow(0x11, rlen, 2)) { Serial.println("SIGN_ERR resp-len"); return false; }
  uint16_t rl = ((uint16_t)rlen[0] << 8) | rlen[1];
  Serial.printf("RESP_LEN %u\n", (unsigned)rl);
  if (rl != 64) { Serial.println("SIGN_ERR resp-badlen"); return false; }

  if (!readRegSlow(0x12, out, 64)) { Serial.println("SIGN_ERR resp-read"); return false; }
  readRegSlow(0x05, &err, 1);                       // 再清一次
  return true;
}

// ---------------------------------------------------------------- 流程

static void printHex(const char *tag, const uint8_t *p, size_t n) {
  Serial.print(tag);
  for (size_t i = 0; i < n; ++i) Serial.printf("%02X", p[i]);
  Serial.println();
}

static void testOne() {
  if (!present()) { Serial.println("RESULT FAIL no-chip"); return; }

  static uint8_t cert[800];
  size_t certLen = 0;
  if (!readCertificate(cert, sizeof(cert), &certLen)) { Serial.println("RESULT FAIL cert"); return; }
  Serial.printf("CERT_LEN %u\n", (unsigned)certLen);

  static uint8_t sig[64];
  if (!signChallenge(sig)) { Serial.println("RESULT FAIL sign"); return; }

  Serial.printf("CERT_HEX ");
  for (size_t i = 0; i < certLen; ++i) Serial.printf("%02X", cert[i]);
  Serial.println();
  printHex("SIG_HEX ", sig, 64);
  Serial.println("RESULT MEASURED");
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Wire.begin(PIN_SDA, PIN_SCL, I2C_HZ);
  Wire.setTimeOut(50);

  Serial.println();
  Serial.println("=== ESP32-S3 产测台 ===");
  Serial.printf("地址 0x%02X / SDA IO%d / SCL IO%d / %lu Hz\n",
                ADDR, PIN_SDA, PIN_SCL, (unsigned long)I2C_HZ);
  Serial.println("插板后按 t，或发 h 看命令");
}

void loop() {
  if (!Serial.available()) { delay(20); return; }
  char c = (char)Serial.read();
  switch (c) {
    case 't': case 'n': testOne(); break;
    case 'i':
      Serial.printf("uptime %lu ms\n", (unsigned long)millis());
      Serial.printf("chip %s\n", present() ? "在" : "不在");
      break;
    case 'h':
      Serial.println("t 测一块 / i 信息 / h 帮助");
      break;
    default: break;
  }
}
