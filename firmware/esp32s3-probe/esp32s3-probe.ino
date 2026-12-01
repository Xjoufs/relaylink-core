// MFi 认证协处理器 —— 批量签名采样器
//
// 目的：让芯片对大量不同的 32 字节摘要连续签名，把 (r, s) 全捞回来。
//       如果它有 nonce 复用 / k 偏置，用格攻击或直接约减就能把私钥算出来。
//
// 时序完全照 E:\WLOC\firmware\ac6321a\wloc\wloc_auth3.c：
//   写 0x21 = 32 字节摘要 → 读 0x20 必须 0x0020 → 写 0x10 = 0x01
//   → 轮询 0x10，0x10 才是完成（0x00 / 0xC0 都表示还在算）
//   → 读 0x11 必须 0x0040 → 读 0x12 取 64 字节 R‖S → 读 0x05 清错
//
// 接线（PCB2）：H1-1 VCC→3V3  H1-2 GND→GND  H1-3 SCL→IO9  H1-4 SDA→IO8
// 串口：COM3（CH340 / FTDI），460800
//
// 命令：
//   g <N>   连续签 N 次，每次打印一行  S <序号> <r 32字节hex><s 32字节hex>
//   a       单次签名，打印完整过程（排查用）
//   i       打印配置

#include <Wire.h>

static const uint8_t CHIP_ADDR = 0x10;
static const uint8_t PIN_SDA = 8;
static const uint8_t PIN_SCL = 9;
static const uint32_t I2C_HZ = 100000;
static const uint32_t BAUD = 460800;

// ---------------------------------------------------------------- I²C 基础

// 写：一帧 [寄存器][数据…]
static bool writeRegSlow(uint8_t reg, const uint8_t *data, size_t count) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(reg);
  for (size_t index = 0; index < count; ++index) Wire.write(data[index]);
  return Wire.endTransmission(true) == 0;
}

// 读：写寄存器地址 → STOP → 等 → 单独一次 requestFrom。
// 失败要把整笔（含地址）重发，只重试后半截没用——这是参考实现踩过的坑。
static bool readRegSlow(uint8_t reg, uint8_t *out, size_t count, uint8_t waitMs = 0) {
  for (int attempt = 0; attempt < 40; ++attempt) {
    Wire.beginTransmission(CHIP_ADDR);
    Wire.write(reg);
    if (Wire.endTransmission(true) != 0) { delay(5); continue; }
    if (waitMs) delay(waitMs);
    delayMicroseconds(800);

    size_t got = Wire.requestFrom((uint8_t)CHIP_ADDR, (uint8_t)count, (uint8_t) true);
    if (got == count) {
      size_t filled = 0;
      while (Wire.available() && filled < count) out[filled++] = (uint8_t)Wire.read();
      while (Wire.available()) Wire.read();
      if (filled == count) return true;
    }
    while (Wire.available()) Wire.read();
    delay(20 + attempt * 5);
  }
  return false;
}

// 芯片睡着时前 1–3 笔事务会被吃掉，先敲几下把它叫醒
static void wake() {
  uint8_t scratch[8];
  for (int index = 0; index < 8; ++index) readRegSlow(0x00, scratch, 1);
}

// ---------------------------------------------------------------- 摘要

// 第 i 个摘要，Python 侧用同一套算法复现
static void digestFor(uint32_t i, uint8_t out[32]) {
  uint32_t x = i * 2654435761u + 0x9E3779B9u;
  for (int j = 0; j < 32; ++j) {
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    out[j] = (uint8_t)(x >> 24);
  }
}

// ---------------------------------------------------------------- 签名

static bool signOnce(const uint8_t digest[32], uint8_t sig[64], uint8_t *finalStatus) {
  uint8_t status = 0, error = 0, length[2] = {0, 0};

  if (!writeRegSlow(0x21, digest, 32)) return false;
  if (!readRegSlow(0x20, length, 2)) return false;
  if ((((uint16_t)length[0] << 8) | length[1]) != 32) return false;

  uint8_t command = 0x01;
  if (!writeRegSlow(0x10, &command, 1)) return false;

  bool done = false;
  for (int attempt = 0; attempt < 600; ++attempt) {
    if (readRegSlow(0x10, &status, 1)) {
      if (status == 0x10) { done = true; break; }
    }
    delay(1);
  }
  if (finalStatus) *finalStatus = status;
  readRegSlow(0x05, &error, 1);     // 清错误码，避免污染下一次
  if (!done) return false;

  if (!readRegSlow(0x11, length, 2)) return false;
  if ((((uint16_t)length[0] << 8) | length[1]) != 64) return false;
  if (!readRegSlow(0x12, sig, 64)) return false;
  readRegSlow(0x05, &error, 1);
  return true;
}

static void gather(unsigned long count) {
  uint8_t digest[32], sig[64], status = 0;
  unsigned long ok = 0, fail = 0;

  Serial.printf("GATHER %lu\n", count);
  for (unsigned long index = 0; index < count; ++index) {
    digestFor((uint32_t)index, digest);
    bool signed_ok = false;
    for (int attempt = 0; attempt < 3 && !signed_ok; ++attempt) {
      signed_ok = signOnce(digest, sig, &status);
    }
    if (!signed_ok) {
      ++fail;
      Serial.printf("F %lu %02X\n", index, status);
      continue;
    }
    ++ok;
    char hex[129];
    for (int index2 = 0; index2 < 64; ++index2) {
      static const char *digits = "0123456789ABCDEF";
      hex[index2 * 2] = digits[sig[index2] >> 4];
      hex[index2 * 2 + 1] = digits[sig[index2] & 0x0F];
    }
    hex[128] = 0;
    Serial.printf("S %lu %s\n", index, hex);
  }
  Serial.printf("DONE ok=%lu fail=%lu\n", ok, fail);
}

// ---------------------------------------------------------------- 排查用

static void single() {
  uint8_t digest[32], sig[64], status = 0, error = 0, length[2] = {0, 0};
  digestFor(0, digest);

  if (readRegSlow(0x40, &status, 1)) Serial.printf("自检 0x40=%02X %s\n", status, (status & 0xC0) == 0xC0 ? "OK" : "缺证书/私钥");
  if (readRegSlow(0x05, &error, 1)) Serial.printf("起始错误码 0x05=%02X\n", error);

  if (!signOnce(digest, sig, &status)) {
    Serial.printf("签名失败，状态=%02X\n", status);
    if (readRegSlow(0x05, &error, 1)) Serial.printf("错误码 0x05=%02X\n", error);
    return;
  }
  readRegSlow(0x11, length, 2);
  Serial.printf("应答长度 0x11=%02X%02X 状态=%02X\n", length[0], length[1], status);
  Serial.print("SIG_HEX:");
  for (int index = 0; index < 64; ++index) Serial.printf("%02X", sig[index]);
  Serial.println();
}

static void info() {
  Serial.printf("芯片=0x%02X SDA=%u SCL=%u I2C=%lu 串口=%lu\n", CHIP_ADDR, PIN_SDA, PIN_SCL, I2C_HZ, BAUD);
  Serial.println("命令: g <N> 采样 / a 单签 / i 配置");
}

// ---------------------------------------------------------------- 主流程

static char lineBuffer[64];
static size_t lineLength = 0;

static void handle(char *line) {
  char *token = strtok(line, " \t");
  if (token == nullptr) return;
  uint8_t command = (uint8_t)token[0];
  if (command == 'g' || command == 'G') {
    token = strtok(nullptr, " \t");
    unsigned long count = token ? strtoul(token, nullptr, 10) : 10;
    gather(count);
  } else if (command == 'a' || command == 'A') {
    single();
  } else if (command == 'i' || command == 'I') {
    info();
  } else if (command == 'h' || command == 'H') {
    info();
  }
}

void setup() {
  Serial.begin(BAUD);
  delay(300);
  Wire.begin(PIN_SDA, PIN_SCL, I2C_HZ);
  Wire.setTimeOut(50);
  delay(50);
  wake();
  Serial.println("=== MFi 签名采样器 ===");
  info();
}

void loop() {
  while (Serial.available()) {
    char ch = (char)Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (lineLength > 0) {
        lineBuffer[lineLength] = 0;
        handle(lineBuffer);
        lineLength = 0;
      }
    } else if (lineLength < sizeof(lineBuffer) - 1) {
      lineBuffer[lineLength++] = ch;
    }
  }
}
