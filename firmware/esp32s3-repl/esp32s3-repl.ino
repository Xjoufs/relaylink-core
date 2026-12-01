// 交互式 I²C 调试台：不用每次重烧固件，直接在串口里敲命令试协议。
//
// 为什么要有这个：这颗芯片的寄存器含义至今没对上，改一次假设就烧一次固件，
// 一轮十几分钟。做成命令台之后，一轮就是敲一行。
//
// 命令（一行一条，十六进制，大小写都行）：
//   w 30 00           往寄存器 0x30 写一个字节 0x00
//   w 20 00 80        往 0x20 写两个字节
//   r 30 8            从 0x30 读 8 字节（重复起始 + 每 8 字节连读）
//   r 10 16           读 16 字节
//   p                 跑一遍已知可用的"定位"前导（读证书前那串）
//   c                 用当前最可靠的方法完整读一遍证书，确认芯片还活着
//   b                 总线恢复：SCL 打 9 个脉冲，把卡住的从机放掉
//   d N               延时 N 毫秒
//
// 接线（PCB2）：H1-1 VCC→3V3  H1-2 GND→GND  H1-3 SCL→IO9  H1-4 SDA→IO8

#include <Wire.h>

static const uint8_t CHIP_ADDR = 0x10;
static const int PIN_SDA = 8;
static const int PIN_SCL = 9;

static char lineBuffer[160];
static size_t lineLength = 0;

static void dumpBytes(const uint8_t *data, size_t length) {
  for (size_t index = 0; index < length; ++index) {
    Serial.printf("%02X ", data[index]);
  }
}

// 读：写寄存器地址不松手，之后每 8 字节连读，最后才 STOP。
static size_t readRegisters(uint8_t reg, uint8_t *out, size_t want) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(reg);
  uint8_t status = Wire.endTransmission(false);

  size_t got = 0;
  while (got < want) {
    size_t chunk = (want - got) < 8 ? (want - got) : 8;
    size_t received = Wire.requestFrom((uint8_t)CHIP_ADDR, (uint8_t)chunk, (uint8_t)false);
    if (received == 0) break;
    while (Wire.available() && got < want) {
      out[got++] = (uint8_t)Wire.read();
    }
    if (received < chunk) break;
  }
  Wire.endTransmission(true);
  Serial.printf("  (写地址 st=%u)\n", (unsigned)status);
  return got;
}

static uint8_t writeRegisters(uint8_t reg, const uint8_t *data, size_t length) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(reg);
  for (size_t index = 0; index < length; ++index) {
    Wire.write(data[index]);
  }
  return Wire.endTransmission(true);
}

// 已知可用的前导：把这一串地址各写一次（stop 与 rep 各一次），每处读 8 字节丢掉。
static void positionPointer() {
  static const uint8_t seeds[] = {0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x0A, 0x10, 0x11, 0x20, 0x30};
  uint8_t scratch[8];
  for (size_t index = 0; index < sizeof(seeds); ++index) {
    Wire.beginTransmission(CHIP_ADDR);
    Wire.write(seeds[index]);
    Wire.endTransmission(true);

    Wire.beginTransmission(CHIP_ADDR);
    Wire.write(seeds[index]);
    Wire.endTransmission(false);
    for (int chunk = 0; chunk < 1; ++chunk) {
      if (Wire.requestFrom((uint8_t)CHIP_ADDR, (uint8_t)8, (uint8_t)false) == 8) {
        for (int byte = 0; byte < 8; ++byte) scratch[byte] = (uint8_t)Wire.read();
      }
    }
    Wire.endTransmission(true);
  }
  Serial.println("  (前导完成)");
}

static void readCertificate() {
  uint8_t header[8];
  if (readRegisters(0x40, header, 8) == 0) {
    Serial.println("  读 0x40 无数据");
    return;
  }
  size_t declared = ((size_t)header[0] << 8 | header[1]) + 2;
  Serial.printf("  声明长度 %u\n", (unsigned)declared);
  if (declared < 8 || declared > 1024) {
    Serial.println("  长度不合理，可能状态被污染");
    return;
  }
  static uint8_t body[1024];
  size_t got = readRegisters(0x40, body, declared);
  Serial.printf("  实读 %u 字节，头 16：", (unsigned)got);
  dumpBytes(body, got < 16 ? got : 16);
  Serial.println();
}

static void busRecover() {
  Wire.end();
  pinMode(PIN_SCL, OUTPUT);
  pinMode(PIN_SDA, INPUT_PULLUP);
  for (int pulse = 0; pulse < 9; ++pulse) {
    digitalWrite(PIN_SCL, LOW);
    delayMicroseconds(5);
    digitalWrite(PIN_SCL, HIGH);
    delayMicroseconds(5);
  }
  pinMode(PIN_SCL, INPUT_PULLUP);
  Wire.begin(PIN_SDA, PIN_SCL, 100000);
  Serial.println("  (总线已复位)");
}

static int hexValue(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// 一个 token 可能是 "05"，也可能是一长串连写的 "00010203…"。
// 之前只按前者处理，导致 32 字节挑战实际只发出去 1 个字节 —— 整条认证链因此失效。
static size_t appendHexToken(const char *token, uint8_t *out, size_t capacity) {
  size_t length = strlen(token);
  size_t count = 0;
  if (length <= 2) {
    if (capacity > 0) out[count++] = (uint8_t)strtol(token, nullptr, 16);
    return count;
  }
  for (size_t index = 0; index + 1 < length && count < capacity; index += 2) {
    int high = hexValue(token[index]);
    int low = hexValue(token[index + 1]);
    if (high < 0 || low < 0) break;
    out[count++] = (uint8_t)((high << 4) | low);
  }
  return count;
}

// 这颗芯片睡着时前几笔事务会被吃掉：写返回 st=4，读返回 0 字节。
// 先用几次空读把它叫醒，再开始真正的流程。
static void wakeChip() {
  static uint8_t scratch[8];
  for (int attempt = 0; attempt < 4; ++attempt) {
    readRegisters(0x00, scratch, 8);
    delay(10);
  }
}

static bool writeRetry(uint8_t reg, const uint8_t *data, size_t length, const char *label) {
  uint8_t status = 0xFF;
  for (int attempt = 0; attempt < 5; ++attempt) {
    status = writeRegisters(reg, data, length);
    if (status == 0) break;
    delay(20);
  }
  Serial.printf("写%s: st=%u\n", label, (unsigned)status);
  return status == 0;
}

// 一条龙：写挑战 → 起流程 → 把应答整段吐出来。
// 之前手动一步步敲，中间任何一次读都会把内部指针挪走，读回来的就是别的地址的内容。
static void signAndDump() {
  wakeChip();

  uint8_t challenge[32];
  for (size_t index = 0; index < sizeof(challenge); ++index) challenge[index] = (uint8_t)index;

  uint8_t length = 32;
  writeRetry(0x20, &length, 1, "挑战长度 0x20");
  writeRetry(0x21, challenge, sizeof(challenge), "挑战数据 32 字节");
  uint8_t responseLength[1] = {0x80};
  writeRetry(0x11, responseLength, 1, "应答长度 0x80");
  uint8_t control[1] = {0x01};
  writeRetry(0x10, control, 1, "控制 0x01");
  delay(300);

  static uint8_t buffer[200];
  static uint8_t peek[4];
  static uint8_t statusByte[1];
  // 照抄那次成功的手工序列：先把状态读两次，再把长度读两次，最后才读数据。
  readRegisters(0x10, statusByte, 1); delay(10);
  readRegisters(0x10, statusByte, 1); delay(10);
  readRegisters(0x11, peek, 2); delay(10);
  readRegisters(0x11, peek, 2); delay(10);
  Serial.printf("状态 0x10=%02X 长度 0x11=%02X%02X\n", statusByte[0], peek[0], peek[1]);
  size_t got = 0;
  for (int attempt = 0; attempt < 5 && got == 0; ++attempt) {
    got = readRegisters(0x12, buffer, 66);
    if (got == 0) delay(20);
  }
  Serial.printf("应答 %u 字节\n", (unsigned)got);
  if (got > 0) {
    Serial.print("SIG_HEX:");
    for (size_t index = 0; index < got; ++index) Serial.printf("%02X", buffer[index]);
    Serial.println();
  }
}

// ---- 协议 3.0 的正解（照固件 wloc_auth3.c 的时序）----
// 关键差异：写寄存器地址后必须 STOP、再等 800us（0x30..0x35 是 10ms），
// 然后单独发一次读事务；不是 repeated start 连读。
static bool readRegSlow(uint8_t reg, uint8_t *out, size_t count) {
  for (int attempt = 0; attempt < 60; ++attempt) {         // 计算期间会 NAK，重试到 1.2 秒
    Wire.beginTransmission(CHIP_ADDR);
    Wire.write(reg);
    if (Wire.endTransmission(true) == 0) {
      delayMicroseconds((reg >= 0x30 && reg <= 0x35) ? 10000 : (reg == 0x4E ? 1000 : 800));
      size_t got = 0;
      bool ok = true;
      while (got < count) {
        size_t chunk = (count - got) < 32 ? (count - got) : 32;
        size_t received = Wire.requestFrom((uint8_t)CHIP_ADDR, (uint8_t)chunk, (uint8_t)true);
        if (received != chunk) { ok = false; break; }
        while (Wire.available() && got < count) out[got++] = (uint8_t)Wire.read();
      }
      if (ok && got == count) return true;
    }
    delay(2);
  }
  return false;
}

static bool writeRegSlow(uint8_t reg, const uint8_t *data, size_t count) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(reg);
  for (size_t index = 0; index < count; ++index) Wire.write(data[index]);
  return Wire.endTransmission(true) == 0;
}

static void auth3Sign() {
  uint8_t status = 0, error = 0, length[2] = {0, 0};
  uint8_t challenge[32];
  for (size_t index = 0; index < sizeof(challenge); ++index) challenge[index] = (uint8_t)index;

  if (!readRegSlow(0x40, &status, 1)) { Serial.println("读自检 0x40 失败"); return; }
  Serial.printf("自检 0x40=%02X %s\n", status, (status & 0xC0) == 0xC0 ? "OK" : "证书/私钥缺失");
  if (readRegSlow(0x05, &error, 1)) Serial.printf("错误码 0x05=%02X（读后清零）\n", error);

  if (!writeRegSlow(0x21, challenge, sizeof(challenge))) { Serial.println("写挑战 0x21 失败"); return; }
  if (!readRegSlow(0x20, length, 2)) { Serial.println("读挑战长度 0x20 失败"); return; }
  Serial.printf("挑战长度 0x20=%02X%02X\n", length[0], length[1]);
  if (((uint16_t)length[0] << 8 | length[1]) != 32) { Serial.println("挑战长度不是 32，停"); return; }

  uint8_t command = 1;
  if (!writeRegSlow(0x10, &command, 1)) { Serial.println("写控制 0x10 失败"); return; }
  if (readRegSlow(0x05, &error, 1)) Serial.printf("命令后立即读 0x05=%02X\n", error);

  bool done = false;
  for (int attempt = 0; attempt < 200; ++attempt) {
    if (!readRegSlow(0x10, &status, 1)) break;
    if (status == 0x10) { done = true; break; }          // 参考实现里这是"算完了"
    if (status == 0x00 || status == 0xC0) { delay(2); continue; }   // 还在算          // 还在算
    break;                                               // C0 之类：出错位，但仍去把结果读出来看看
  }
  Serial.printf("轮询结束 done=%d 状态=%02X\n", done ? 1 : 0, status);
  if (readRegSlow(0x05, &error, 1)) Serial.printf("轮询后错误码 0x05=%02X\n", error);

  if (!readRegSlow(0x11, length, 2)) { Serial.println("读应答长度 0x11 失败"); return; }
  Serial.printf("应答长度 0x11=%02X%02X\n", length[0], length[1]);
  uint8_t signature[64];
  if (!readRegSlow(0x12, signature, sizeof(signature))) { Serial.println("读应答 0x12 失败"); return; }
  Serial.print("SIG_HEX:");
  for (size_t index = 0; index < sizeof(signature); ++index) Serial.printf("%02X", signature[index]);
  Serial.println();
  if (readRegSlow(0x05, &error, 1)) Serial.printf("尾错误码 0x05=%02X\n", error);
}

static void runCommand(char *line) {
  char *token = strtok(line, " \t");
  if (token == nullptr) return;
  char command = token[0];

  if (command == 'w' || command == 'W') {
    token = strtok(nullptr, " \t");
    if (token == nullptr) return;
    long reg = strtol(token, nullptr, 16);
    static uint8_t payload[256];
    size_t count = 0;
    while ((token = strtok(nullptr, " \t")) != nullptr && count < sizeof(payload)) {
      count += appendHexToken(token, payload + count, sizeof(payload) - count);
    }
    uint8_t status = writeRegisters((uint8_t)reg, payload, count);
    Serial.printf("W %02X [%u 字节] st=%u\n", (unsigned)reg, (unsigned)count, (unsigned)status);
    return;
  }

  if (command == 'r' || command == 'R') {
    char *regText = strtok(nullptr, " \t");
    char *countText = strtok(nullptr, " \t");
    if (regText == nullptr) return;
    long reg = strtol(regText, nullptr, 16);
    long want = countText ? strtol(countText, nullptr, 10) : 8;
    if (want <= 0 || want > 1024) return;
    static uint8_t buffer[1024];
    size_t got = 0;
    // 这颗芯片睡着时第一笔事务会被吃掉（读到 0 字节），大写 R 自动重试到拿到数据为止。
    int attempts = (command == 'R') ? 5 : 1;
    for (int attempt = 0; attempt < attempts; ++attempt) {
      got = readRegisters((uint8_t)reg, buffer, (size_t)want);
      if (got > 0) break;
      delay(20);
    }
    if (got == 0) {
      Serial.printf("R %02X 空\n", (unsigned)reg);   // 不打印空行，避免把终端刷死
      return;
    }
    Serial.printf("R %02X [%u 字节]: ", (unsigned)reg, (unsigned)got);
    dumpBytes(buffer, got < 32 ? got : 32);
    Serial.println();
    return;
  }

  if (command == 'p') { positionPointer(); return; }
  if (command == 'a') { auth3Sign(); return; }
  if (command == 'S') { signAndDump(); return; }
  if (command == 'c') { readCertificate(); return; }
  if (command == 'b') { busRecover(); return; }

  if (command == 'd') {
    char *amount = strtok(nullptr, " \t");
    int ms = amount ? atoi(amount) : 10;
    delay(ms);
    Serial.printf("  (等 %d ms)\n", ms);
    return;
  }

  Serial.println("  ? 未知命令（w/r/p/c/b/d）");
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("=== I²C 调试台 ===");
  Serial.printf("SDA=IO%d SCL=IO%d 从机 0x%02X\n", PIN_SDA, PIN_SCL, CHIP_ADDR);
  Wire.begin(PIN_SDA, PIN_SCL, 100000);
  Wire.setTimeOut(50);
  Serial.println("命令：w 寄存器 数据… / r 寄存器 字节数 / p / c / b / d 毫秒");
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      lineBuffer[lineLength] = '\0';
      if (lineLength > 0) {
        // 串口线在 115200 下偶尔会把同一行重放，这里 250 ms 内收到完全相同的行就丢掉，
        // 否则一条命令会被执行几十次，输出把终端刷死。
        static char lastLine[160] = {0};
        static unsigned long lastMillis = 0;
        unsigned long now = millis();
        if (strcmp(lineBuffer, lastLine) != 0 || now - lastMillis > 250) {
          strncpy(lastLine, lineBuffer, sizeof(lastLine) - 1);
          lastLine[sizeof(lastLine) - 1] = '\0';
          lastMillis = now;
          runCommand(lineBuffer);
          while (Serial.available()) Serial.read();   // 丢掉残留字节，防止同一行被重放
        }
      }
      lineLength = 0;
      continue;
    }
    if (lineLength < sizeof(lineBuffer) - 1) lineBuffer[lineLength++] = c;
  }
  delay(5);
}
