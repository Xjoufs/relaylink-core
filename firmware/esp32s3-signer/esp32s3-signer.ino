// ESP32-S3 MFi 签名器
//
// 目标：把 PC / iPhone 发来的"取证书""签名"两件事，转给挂在 I²C 上的 Apple 认证协处理器。
//
// 这颗芯片已经实测到的性质：
//   · I²C 地址 0x10（7 位），总线空闲时 SDA/SCL 都被上拉为高。
//   · 读法：写"寄存器地址"后**不要发 STOP**，用重复起始转读，芯片就会从该寄存器开始连续吐字节；
//     一出现 STOP 就把窗口关掉，后面的读只剩 0。
//   · 寄存器整体比 Apple《Authentication Coprocessor 2.0C》文档晚 0x10：
//       文档 0x00（版本块）→ 芯片 0x10
//       文档 0x10（认证控制）→ 芯片 0x20
//       文档 0x11（应答长度）→ 芯片 0x21
//       文档 0x12（应答数据）→ 芯片 0x22
//       文档 0x20（挑战长度）→ 芯片 0x30
//       文档 0x21（挑战数据）→ 芯片 0x31
//       文档 0x30（证书长度）→ 芯片 0x40
//       文档 0x31+（证书分片）→ 芯片 0x41+
//     实测依据：芯片 0x10 读出 07 01 03 00 00 00 03 00（设备版本 7 / 固件 1 / 协议 3.0），
//     芯片 0x20 读出 80 00（应答缓冲区 128 字节，正是文档的强制值），
//     芯片 0x40 读出 02 60 30 82 02 5C（0x0260 = 608 字节的证书 DER）。
//
// 认证流程（照文档 3.8.2 的步骤，地址加偏移后使用）：
//   写挑战长度 → 写挑战数据 → 写应答长度 0x0080 → 写控制位 1 → 轮询状态 → 读应答长度 → 读应答数据。

#include <WiFi.h>
#include <Wire.h>

// ---------------------------------------------------------------- 配置

#define PIN_SDA 8
#define PIN_SCL 9

static const uint8_t CHIP_ADDR = 0x10;
static const uint32_t I2C_HZ = 100000;
static const uint16_t TCP_PORT = 8765;
static const size_t CERT_CAPACITY = 1024;
static const uint8_t REGISTER_SHIFT = 0x10;

static const char *WIFI_SSID = "WIFI_SSID";
static const char *WIFI_PASS = "WIFI_PASS";

// ---------------------------------------------------------------- 状态

static uint8_t gCertificate[CERT_CAPACITY];
static size_t gCertificateLength = 0;
static WiFiServer server(TCP_PORT);

// ---------------------------------------------------------------- 工具

static void dumpHex(const uint8_t *data, size_t length) {
  for (size_t index = 0; index < length; ++index) {
    Serial.printf("%02X", data[index]);
  }
  Serial.println();
}

// 从某个寄存器地址开始连续读：写地址（不松手）→ 反复 requestFrom(8, 不松手) → 最后才 STOP。
static size_t readStream(uint8_t address, uint8_t *out, size_t want) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(address);
  if (Wire.endTransmission(false) != 0) {
    return 0;
  }

  size_t received = 0;
  int emptyRounds = 0;
  while (received < want && emptyRounds < 4) {
    size_t chunk = Wire.requestFrom((uint16_t)CHIP_ADDR, (size_t)8, (bool)false);
    if (chunk == 0) {
      ++emptyRounds;
      delay(2);
      continue;
    }
    emptyRounds = 0;
    while (Wire.available() && received < want) {
      out[received++] = (uint8_t)Wire.read();
    }
  }
  Wire.endTransmission(true);
  return received;
}

static bool writeRegisters(uint8_t address, const uint8_t *data, size_t length) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(address);
  for (size_t index = 0; index < length; ++index) {
    Wire.write(data[index]);
  }
  return Wire.endTransmission(true) == 0;
}

// ---------------------------------------------------------------- 证书

static bool acquireCertificate() {
  gCertificateLength = 0;

  uint8_t header[2] = {0, 0};
  if (readStream((uint8_t)(0x40 + REGISTER_SHIFT - 0x10 + 0x00), header, 2) < 2) {
    // 上面这种写法只是为了让偏移只有一个来源；实际等价于读 0x40
    Serial.println("CERT: 读长度失败");
    return false;
  }
  size_t declared = ((size_t)header[0] << 8) | header[1];
  Serial.printf("CERT_DECLARED: %u\n", (unsigned)declared);
  if (declared == 0 || declared > CERT_CAPACITY) {
    return false;
  }

  size_t received = readStream((uint8_t)0x40, gCertificate, declared);
  gCertificateLength = received;
  Serial.printf("CERT_BYTES: %u\n", (unsigned)received);
  if (received != declared) {
    return false;
  }
  Serial.print("CERT_HEX: ");
  dumpHex(gCertificate, received);
  return true;
}

// ---------------------------------------------------------------- 认证（签名）

static int runChallenge(uint8_t shift, const uint8_t *challenge, size_t challengeLength,
                        uint8_t *response, size_t *responseLength) {
  const uint8_t control = (uint8_t)(0x10 + shift);
  const uint8_t responseLengthReg = (uint8_t)(0x11 + shift);
  const uint8_t responseDataReg = (uint8_t)(0x12 + shift);
  const uint8_t challengeLengthReg = (uint8_t)(0x20 + shift);
  const uint8_t challengeDataReg = (uint8_t)(0x21 + shift);

  uint8_t lengthBytes[2] = {(uint8_t)(challengeLength >> 8), (uint8_t)(challengeLength & 0xFF)};
  if (!writeRegisters(challengeLengthReg, lengthBytes, 2)) {
    Serial.printf("  步骤1 写挑战长度(0x%02X) 失败\n", challengeLengthReg);
    return -1;
  }
  delay(5);

  if (!writeRegisters(challengeDataReg, challenge, challengeLength)) {
    Serial.printf("  步骤2 写挑战数据(0x%02X) 失败\n", challengeDataReg);
    return -2;
  }
  delay(5);

  uint8_t buffer[2] = {0x00, 0x80};
  if (!writeRegisters(responseLengthReg, buffer, 2)) {
    Serial.printf("  步骤3 写应答长度(0x%02X) 失败\n", responseLengthReg);
    return -3;
  }
  delay(5);

  uint8_t start[1] = {0x01};
  if (!writeRegisters(control, start, 1)) {
    Serial.printf("  步骤4 写控制(0x%02X) 失败\n", control);
    return -4;
  }

  uint8_t status = 0;
  for (int attempt = 0; attempt < 50; ++attempt) {
    delay(10);
    if (readStream(control, &status, 1) != 1) {
      continue;
    }
    if ((status & 0x07) != 0) {
      break;
    }
  }
  Serial.printf("  状态=0x%02X\n", status);
  if ((status & 0x07) == 0) {
    return -5;
  }

  uint8_t declaredBytes[2] = {0, 0};
  if (readStream(responseLengthReg, declaredBytes, 2) != 2) {
    return -6;
  }
  size_t declared = ((size_t)declaredBytes[0] << 8) | declaredBytes[1];
  Serial.printf("  应答长度=%u\n", (unsigned)declared);
  if (declared == 0 || declared > 128) {
    return -7;
  }

  size_t received = readStream(responseDataReg, response, declared);
  *responseLength = received;
  return (int)received;
}

static bool signDigest(const uint8_t *digest, size_t length, uint8_t *signature, size_t *written) {
  if (length != 32) {
    return false;
  }
  int result = runChallenge(REGISTER_SHIFT, digest, length, signature, written);
  return result > 0;
}

// 被动快照：只读不写，用来判断供电复位后芯片自己报什么。
static void printBootSnapshot() {
  uint8_t version[8];
  size_t versionLength = readStream(0x10, version, sizeof(version));
  Serial.printf("版本块(%u): ", (unsigned)versionLength);
  dumpHex(version, versionLength);
}

// 穷举签名命令。判据不在这里做——把可疑响应压缩后打出来，
// 由 PC 侧用证书公钥验签，能验通的那条就是答案。
// 输出必须克制：证书回放会占满每一条，全打出来会淹掉串口。
static bool looksLikeCertificate(const uint8_t *data, size_t length) {
  if (length >= 2 && data[0] == 0x02 && data[1] == 0x60) {
    return true;   // 证书长度前缀
  }
  if (length >= 2 && data[0] == 0x30 && data[1] == 0x82) {
    return true;   // DER SEQUENCE
  }
  return false;
}

static void sweepSign() {
  static const uint8_t digest[32] = {
      0x9F, 0x2C, 0x51, 0x7A, 0x86, 0x1B, 0xD4, 0x33,
      0xE0, 0x65, 0x0A, 0x97, 0x4C, 0xB8, 0x12, 0xFD,
      0x37, 0x8E, 0xC1, 0x5B, 0x6A, 0x03, 0x99, 0x24,
      0x7B, 0xD2, 0x48, 0x5E, 0xA6, 0x11, 0x8C, 0x70};

  Serial.print("摘要: ");
  dumpHex(digest, 32);

  int reported = 0;
  for (int op = 0; op <= 0xFF; ++op) {
    for (int framing = 0; framing < 2; ++framing) {
      uint8_t response[64];
      size_t length = 0;
      if (framing == 0) {
        length = readStream((uint8_t)op, response, 64);
      } else if (writeRegisters((uint8_t)op, digest, 32)) {
        length = readStream((uint8_t)op, response, 64);
      }

      if (length < 32) {
        continue;
      }
      bool anyNonZero = false;
      for (size_t index = 0; index < length; ++index) {
        if (response[index] != 0x00) { anyNonZero = true; break; }
      }
      if (!anyNonZero || looksLikeCertificate(response, length)) {
        continue;
      }

      Serial.printf("%c %02X: ", framing == 0 ? 'A' : 'B', (unsigned)op);
      dumpHex(response, length < 16 ? length : 16);
      if (++reported >= 40) {
        Serial.println("（已报 40 条，停止）");
        return;
      }
    }
  }
  Serial.printf("扫描结束，可疑 %d 条\n", reported);
}

static void runDiagnostics() {
  // 1. 写进去的挑战数据能不能原样读回来？能，说明写通路正常、0x31 就是挑战缓冲。
  uint8_t pattern[32];
  for (size_t index = 0; index < 32; ++index) {
    pattern[index] = (uint8_t)(0xA0 + index);
  }
  writeRegisters(0x31, pattern, sizeof(pattern));
  uint8_t echo[32];
  size_t echoLength = readStream(0x31, echo, sizeof(echo));
  Serial.printf("挑战回读(%u): ", (unsigned)echoLength);
  dumpHex(echo, echoLength);

  // 2. 应答长度写 0x0080 后读回。
  static const uint8_t responseLength[2] = {0x00, 0x80};
  writeRegisters(0x21, responseLength, 2);
  uint8_t lengthBack[2];
  size_t lengthLength = readStream(0x21, lengthBack, sizeof(lengthBack));
  Serial.printf("应答长度回读(%u): ", (unsigned)lengthLength);
  dumpHex(lengthBack, lengthLength);

  // 3. 控制位写 1（生成应答），随后立刻连读控制寄存器看 PROC_RESULTS。
  static const uint8_t control = 0x01;
  writeRegisters(0x20, &control, 1);
  for (int attempt = 0; attempt < 8; ++attempt) {
    uint8_t status = 0xFF;
    readStream(0x20, &status, 1);
    Serial.printf("  控制轮询 %d: 0x%02X\n", attempt, status);
    delay(20);
  }
}

static void tryAuthSequence() {
  uint8_t challenge[32];
  for (size_t index = 0; index < 32; ++index) {
    challenge[index] = (uint8_t)(0x11 + index * 7);
  }
  Serial.print("挑战: ");
  dumpHex(challenge, 32);

  // 文档：读一次 ErrorCode 会清掉控制寄存器里的 ERR_SET，否则后续流程会被拒。
  // 版本块（0x10 起 16 字节）里就包含 ErrorCode，所以整块读一次即可。
  uint8_t versionBlock[16];
  size_t versionLength = readStream(0x10, versionBlock, sizeof(versionBlock));
  Serial.print("版本块: ");
  dumpHex(versionBlock, versionLength);
  delay(10);

  static const uint8_t shifts[] = {0x10, 0x00};
  for (size_t index = 0; index < sizeof(shifts); ++index) {
    uint8_t response[128];
    size_t responseLength = 0;
    Serial.printf("-- 偏移 0x%02X --\n", shifts[index]);
    int result = runChallenge(shifts[index], challenge, 32, response, &responseLength);
    Serial.printf(" 结果=%d 回读=%u ", result, (unsigned)responseLength);
    dumpHex(response, responseLength < 32 ? responseLength : 32);

    uint8_t controlAfter = 0;
    readStream((uint8_t)(0x10 + shifts[index]), &controlAfter, 1);
    Serial.printf(" 控制寄存器=0x%02X\n", controlAfter);
    delay(30);
  }
}

// ---------------------------------------------------------------- 网络

static void handleClient(WiFiClient &client) {
  static uint8_t payload[4096];

  // 请求：'R' 'L' | op | 长度(2 大端) | 数据
  uint8_t header[5];
  if (client.readBytes(header, sizeof(header)) != sizeof(header)) {
    return;
  }
  if (header[0] != 'R' || header[1] != 'L') {
    return;
  }
  size_t bodyLength = ((size_t)header[3] << 8) | header[4];
  if (bodyLength > sizeof(payload)) {
    return;
  }
  if (bodyLength > 0 && client.readBytes(payload, bodyLength) != bodyLength) {
    return;
  }

  uint8_t replyPayload[640];
  size_t replyLength = 0;
  uint8_t status = 0;

  if (header[2] == 0x01) {
    if (gCertificateLength == 0 && !acquireCertificate()) {
      status = 1;
    } else {
      memcpy(replyPayload, gCertificate, gCertificateLength);
      replyLength = gCertificateLength;
    }
  } else if (header[2] == 0x02) {
    size_t signatureLength = 0;
    if (!signDigest(payload, bodyLength, replyPayload, &signatureLength)) {
      status = 1;
    } else {
      replyLength = signatureLength;
    }
  } else {
    status = 1;
  }

  uint8_t replyHeader[3] = {status, (uint8_t)(replyLength >> 8), (uint8_t)(replyLength & 0xFF)};
  client.write(replyHeader, sizeof(replyHeader));
  if (replyLength > 0) {
    client.write(replyPayload, replyLength);
  }
  client.flush();
  delay(5);
  client.stop();
}

static void connectWiFi() {
  if (strcmp(WIFI_SSID, "WIFI_SSID") == 0) {
    Serial.println("WIFI: 未配置，只做 I²C");
    return;
  }

  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("WIFI: 连接中");
  for (int attempt = 0; attempt < 40 && WiFi.status() != WL_CONNECTED; ++attempt) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("WIFI: %s\n", WiFi.localIP().toString().c_str());
    server.begin();
  } else {
    Serial.println("WIFI: 未连上");
  }
}

// ---------------------------------------------------------------- 生命周期

void setup() {
  Serial.begin(115200);
  delay(400);
  Serial.println("\n=== ESP32-S3 MFi 签名器 ===");

  Wire.begin(PIN_SDA, PIN_SCL, I2C_HZ);
  Wire.setTimeOut(50);

  // 开机只做被动快照与一组诊断，不自动跑认证流程。
  // 想主动重跑就发串口命令 d（诊断）、a（认证）、c（证书）。
  printBootSnapshot();
  sweepSign();
  connectWiFi();
}

void loop() {
  if (WiFi.status() == WL_CONNECTED) {
    WiFiClient client = server.available();
    if (client) {
      handleClient(client);
    }
  }

  if (!Serial.available()) {
    return;
  }

  char command = (char)Serial.read();
  if (command == 'c') {
    acquireCertificate();
  } else if (command == 'a') {
    tryAuthSequence();
  } else if (command == 'd') {
    runDiagnostics();
  } else if (command == 'S') {
    sweepSign();
  } else if (command == 's') {
    uint8_t digest[32];
    for (size_t index = 0; index < 32; ++index) {
      digest[index] = (uint8_t)index;
    }
    uint8_t signature[128];
    size_t signatureLength = 0;
    if (signDigest(digest, 32, signature, &signatureLength)) {
      Serial.print("签名: ");
      dumpHex(signature, signatureLength);
    } else {
      Serial.println("签名失败");
    }
  } else if (command == 'i') {
    Serial.printf("网络: %s\n", WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "未连接");
    Serial.printf("证书: %u 字节\n", (unsigned)gCertificateLength);
  }
}
