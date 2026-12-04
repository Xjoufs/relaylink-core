// ESP32-S3 签名服务器：把 MFi 认证协处理器变成一个可以远程调用的签名端点。
//
// 为什么要这个：
//   私钥在芯片里出不来，所以"签名"这件事只能发生在芯片旁边。
//   云端签名机的本质不是"存一份私钥"，而是"让一颗芯片一直插在服务器上"。
//   手机 App 每次连接时把 32 字节挑战发过来，这里算完 64 字节签名送回去。
//
// 线协议（与 Sources/RelayLink/SigningBackend.swift 里的 SignatureRelayCodec 完全一致）：
//   请求  "RL" | op(1) | len(2, 大端) | payload
//   应答  status(1) | len(2, 大端) | payload         status 0 = 成功
//   op 0x01 取证书    payload 空        → 应答 payload = 证书 DER（608 字节）
//   op 0x02 签名      payload 32 字节    → 应答 payload = 64 字节 R||S
//   op 0x03 健康检查  payload 空        → 应答 payload = 1 字节自检寄存器 (0xC0 = 证书+私钥都在)
//
// 接线：PCB2 的 H1  1=VCC→3V3  2=GND→GND  3=SCL→IO9  4=SDA→IO8
// 烧写：arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=default,USBMode=hwcdc" -u -p COM3 firmware\esp32s3-signserver
//
// 注意：串口日志走 UART0（经板载 CH340/FTDI 到电脑），不占用 WiFi 数据面。

#include <Wire.h>
#include <WiFi.h>

// ---------------------------------------------------------------- 配置

// 注意：真名是弯撇号 U+2019，且结尾带一个空格（扫描器原样打印出来的）
static const char *WIFI_SSID = "Winter\u2019s WIFI ";
static const char *WIFI_PASS = "92190593";

// 拨出模式：填了服务器地址，板子就主动连出去（家里的板子 → 云端中继）。
// 留空 "" 时退回被动监听，台架与热点模式照旧可用。
static const char *SERVER_HOST = "23.27.201.56";   // VPS（主动拨出：板子连出去，家里不需要公网 IP）
static const uint16_t SERVER_PORT = 8766;

static const uint16_t TCP_PORT = 8765;
static const uint8_t CHIP_ADDR = 0x10;
static const int PIN_SDA = 8;
static const int PIN_SCL = 9;
static const uint32_t I2C_HZ = 100000;

// 协议 3.0 的寄存器（与 wloc_auth3.c 一致，勿改）
static const uint8_t REG_VERSION = 0x00;
static const uint8_t REG_ERROR = 0x05;
static const uint8_t REG_CONTROL = 0x10;
static const uint8_t REG_RESPONSE_LEN = 0x11;
static const uint8_t REG_RESPONSE = 0x12;
static const uint8_t REG_SELFTEST = 0x40;
static const uint8_t REG_CERT_LEN = 0x30;
static const uint8_t REG_CERT_PAGE0 = 0x31;

static const uint8_t OP_CERTIFICATE = 0x01;
static const uint8_t OP_SIGN = 0x02;
static const uint8_t OP_HEALTH = 0x03;

static const uint8_t STATUS_OK = 0;
static const uint8_t STATUS_BAD_REQUEST = 1;
static const uint8_t STATUS_CHIP_ERROR = 2;
static const uint8_t STATUS_NO_WIFI = 3;

// ---------------------------------------------------------------- 状态

static WiFiServer server(TCP_PORT);
static WiFiServer httpServer(80);       // 台架用：手机连热点后开浏览器就能验，不必装工具
static bool gApMode = false;            // 热点模式下 WiFi.status() 永远不是 WL_CONNECTED
static uint32_t gWifiRetryAt = 0;         // 断线重连的下一次时间点
static uint32_t gWifiTries = 0;           // 重连次数，日志里看它有没有一直失败
static WiFiClient gBoard;               // 拨出模式下的常连接：中继把它当板子链路
static uint32_t gBoardRetryAt = 0;      // 下次允许拨号的时间点（指数退避）
static uint32_t gBoardBackoff = 2000;
static uint32_t gBoardDials = 0;
static uint8_t gCertificate[640];
static size_t gCertificateLength = 0;
static uint32_t gSignCount = 0;
static uint32_t gSignFail = 0;
static uint32_t gCertHits = 0;

// ---------------------------------------------------------------- 小工具

static void dumpBytes(const uint8_t *data, size_t length) {
  for (size_t index = 0; index < length; ++index) Serial.printf("%02X", data[index]);
}

// 写寄存器地址 → STOP → 等一段 → 单独发一次读事务。
// 这是这颗芯片唯一认的读法：写地址后不能直接 repeated start。
static bool readRegisters(uint8_t reg, uint8_t *out, size_t count) {
  delayMicroseconds((reg >= 0x30 && reg <= 0x35) ? 10000 : (reg == 0x4E ? 1000 : 800));

  for (int attempt = 0; attempt < 60; ++attempt) {   // 计算期间会 NAK，重试到约 1.2 秒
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

static bool writeRegisters(uint8_t reg, const uint8_t *data, size_t count) {
  Wire.beginTransmission(CHIP_ADDR);
  Wire.write(reg);
  for (size_t index = 0; index < count; ++index) Wire.write(data[index]);
  return Wire.endTransmission(true) == 0;
}

// 芯片会睡。睡着时前 1~3 笔事务被吃掉，所以先敲几次把它叫醒。
static bool wakeChip() {
  for (int attempt = 0; attempt < 8; ++attempt) {
    uint8_t probe = 0;
    if (readRegisters(REG_VERSION, &probe, 1) && probe != 0x00 && probe != 0xFF) return true;
    delay(5);
  }
  return false;
}

static bool readSelfTest(uint8_t *out) {
  if (!wakeChip()) return false;
  return readRegisters(REG_SELFTEST, out, 1);
}

// 总线被拉死时给 SCL 打 9 个脉冲，把从机从半截事务里放出来。
static void busRecover() {
  pinMode(PIN_SCL, OUTPUT);
  pinMode(PIN_SDA, INPUT_PULLUP);
  for (int pulse = 0; pulse < 9; ++pulse) {
    digitalWrite(PIN_SCL, LOW);
    delayMicroseconds(5);
    digitalWrite(PIN_SCL, HIGH);
    delayMicroseconds(5);
  }
  pinMode(PIN_SCL, INPUT_PULLUP);
  Wire.begin(PIN_SDA, PIN_SCL, I2C_HZ);
  delay(5);
}

// ---------------------------------------------------------------- 证书

static bool acquireCertificate() {
  if (!wakeChip()) {
    Serial.println("证书：芯片没醒");
    return false;
  }

  uint8_t lengthField[2] = {0, 0};
  if (!readRegisters(REG_CERT_LEN, lengthField, 2)) {
    Serial.println("证书：读长度失败");
    return false;
  }
  size_t declared = ((size_t)lengthField[0] << 8) | lengthField[1];
  if (declared < 400 || declared > 1200) {
    Serial.printf("证书：长度不合理 %u\n", (unsigned)declared);
    return false;
  }
  if (declared > sizeof(gCertificate)) {
    Serial.printf("证书：缓冲不够 %u > %u\n", (unsigned)declared, (unsigned)sizeof(gCertificate));
    return false;
  }

  // 0x31/0x32… 每页 128 字节往上叠。
  size_t offset = 0;
  uint8_t page = 0;
  while (offset < declared && page < 10) {
    size_t want = declared - offset;
    if (want > 128) want = 128;
    if (!readRegisters((uint8_t)(REG_CERT_PAGE0 + page), gCertificate + offset, want)) {
      Serial.printf("证书：第 %u 页失败\n", (unsigned)page);
      return false;
    }
    offset += want;
    ++page;
  }

  gCertificateLength = offset;
  Serial.printf("证书：%u 字节 首页 ", (unsigned)offset);
  dumpBytes(gCertificate, 8);
  Serial.println();
  return offset == declared;
}

// ---------------------------------------------------------------- 签名

// 32 字节挑战 → 64 字节 R||S。这是协议的 3.0 版时序，与 2.0C 手册的四处差异都在这儿：
// 不写 0x20、不写 0x11、完成值是 0x10、计算期返回 0xC0 表示"还在算"。
static bool signDigest(const uint8_t *digest, size_t digestLength, uint8_t out[64]) {
  if (digestLength != 32) return false;

  for (int round = 0; round < 3; ++round) {
    uint8_t status = 0;
    uint8_t error = 0;
    uint8_t lengthField[2] = {0, 0};

    if (!readRegisters(REG_SELFTEST, &status, 1)) { delay(20); continue; }
    if ((status & 0xC0) != 0xC0) {
      Serial.printf("签名：自检 0x40=%02X，证书或私钥缺失\n", status);
      return false;
    }
    readRegisters(REG_ERROR, &error, 1);           // 读一次即清错

    if (!writeRegisters(0x21, digest, 32)) { delay(20); continue; }
    if (!readRegisters(0x20, lengthField, 2)) { delay(20); continue; }
    if ((((uint16_t)lengthField[0] << 8) | lengthField[1]) != 32) {
      Serial.printf("签名：挑战长度 %02X%02X 不是 32\n", lengthField[0], lengthField[1]);
      delay(20);
      continue;
    }

    const uint8_t command = 0x01;
    if (!writeRegisters(REG_CONTROL, &command, 1)) { delay(20); continue; }

    bool done = false;
    for (int attempt = 0; attempt < 1200; ++attempt) {   // 实测一次签名约 430 ms，留到 1.5 秒
      if (!readRegisters(REG_CONTROL, &status, 1)) { delay(2); continue; }
      if (status == 0x10) { done = true; break; }
      if (status == 0x00 || status == 0xC0) { continue; }   // 还在算
      break;
    }

    // 关键：不管轮询有没有等到 0x10，都去读长度。
    // 实测这颗芯片经常一直停在 C0，但结果其实已经就绪——参考实现也是这么干的。
    if (readRegisters(REG_RESPONSE_LEN, lengthField, 2)) {
      uint16_t declared = ((uint16_t)lengthField[0] << 8) | lengthField[1];
      if (declared == 64 && readRegisters(REG_RESPONSE, out, 64)) {
        readRegisters(REG_ERROR, &error, 1);
        if (error == 0) return true;
        Serial.printf("签名：尾错误码 %02X（done=%d 状态 %02X）\n", error, done ? 1 : 0, status);
      } else {
        Serial.printf("签名：轮询没结束 done=%d 状态 %02X 长度 %02X%02X\n",
                      done ? 1 : 0, status, lengthField[0], lengthField[1]);
      }
    }
    delay(20);
    continue;
  }

  busRecover();
  return false;
}

// ---------------------------------------------------------------- 网络

static void reply(WiFiClient &client, uint8_t status, const uint8_t *body, size_t length) {
  uint8_t header[3] = {status, (uint8_t)(length >> 8), (uint8_t)(length & 0xFF)};
  client.write(header, sizeof(header));
  if (length > 0) client.write(body, length);
  client.flush();
}

static void handleClient(WiFiClient &client) {
  static uint8_t payload[256];
  static uint8_t scratch[640];

  client.setTimeout(3000);
  uint8_t header[5];
  if (client.readBytes(header, sizeof(header)) != sizeof(header)) { client.stop(); return; }
  if (header[0] != 'R' || header[1] != 'L') { client.stop(); return; }

  uint8_t op = header[2];
  size_t bodyLength = ((size_t)header[3] << 8) | header[4];
  if (bodyLength > sizeof(payload)) { reply(client, STATUS_BAD_REQUEST, NULL, 0); client.stop(); return; }
  if (bodyLength > 0 && client.readBytes(payload, bodyLength) != bodyLength) { client.stop(); return; }

  if (op == OP_CERTIFICATE) {
    if (gCertificateLength == 0 && !acquireCertificate()) {
      reply(client, STATUS_CHIP_ERROR, NULL, 0);
    } else {
      ++gCertHits;
      reply(client, STATUS_OK, gCertificate, gCertificateLength);
    }
  } else if (op == OP_SIGN) {
    if (bodyLength != 32) {
      reply(client, STATUS_BAD_REQUEST, NULL, 0);
    } else if (signDigest(payload, bodyLength, scratch)) {
      ++gSignCount;
      reply(client, STATUS_OK, scratch, 64);
    } else {
      ++gSignFail;
      reply(client, STATUS_CHIP_ERROR, NULL, 0);
    }
  } else if (op == OP_HEALTH) {
    uint8_t selfTest = 0;
    if (readSelfTest(&selfTest)) {
      reply(client, STATUS_OK, &selfTest, 1);
    } else {
      reply(client, STATUS_CHIP_ERROR, NULL, 0);
    }
  } else {
    reply(client, STATUS_BAD_REQUEST, NULL, 0);
  }

  delay(2);
  client.stop();
}

// ---------------------------------------------------------------- 拨出模式

// 常连接上服务一个请求：答完不关，没数据立刻返回，让 loop 继续跑串口与心跳。
static bool serveBoard(WiFiClient &board) {
  static uint8_t payload[256];
  static uint8_t scratch[640];

  if (!board.available()) return true;              // 空闲
  uint8_t header[5];
  board.setTimeout(3000);
  if (board.readBytes(header, sizeof(header)) != sizeof(header)) return false;
  if (header[0] != 'R' || header[1] != 'L') return false;

  uint8_t op = header[2];
  size_t bodyLength = ((size_t)header[3] << 8) | header[4];
  if (bodyLength > sizeof(payload)) return false;
  if (bodyLength > 0 && board.readBytes(payload, bodyLength) != bodyLength) return false;

  if (op == OP_CERTIFICATE) {
    if (gCertificateLength == 0 && !acquireCertificate()) {
      reply(board, STATUS_CHIP_ERROR, NULL, 0);
    } else {
      ++gCertHits;
      reply(board, STATUS_OK, gCertificate, gCertificateLength);
    }
  } else if (op == OP_SIGN) {
    if (bodyLength != 32) {
      reply(board, STATUS_BAD_REQUEST, NULL, 0);
    } else if (signDigest(payload, bodyLength, scratch)) {
      ++gSignCount;
      reply(board, STATUS_OK, scratch, 64);
    } else {
      ++gSignFail;
      reply(board, STATUS_CHIP_ERROR, NULL, 0);
    }
  } else if (op == OP_HEALTH) {
    uint8_t selfTest = 0;
    if (readSelfTest(&selfTest)) {
      reply(board, STATUS_OK, &selfTest, 1);
    } else {
      reply(board, STATUS_CHIP_ERROR, NULL, 0);
    }
  } else {
    reply(board, STATUS_BAD_REQUEST, NULL, 0);
  }
  return true;
}

static bool serverConfigured() {
  return SERVER_HOST[0] != '\0';
}

static void dialBoard() {
  if (!serverConfigured()) return;
  if (gBoard && gBoard.connected()) return;
  if (millis() < gBoardRetryAt) return;

  gBoard.stop();
  Serial.printf("拨号：连 %s:%u ...\n", SERVER_HOST, SERVER_PORT);
  WiFiClient client;
  if (!client.connect(SERVER_HOST, SERVER_PORT, 5000)) {
    client.stop();
    gBoardBackoff = gBoardBackoff * 2 > 60000 ? 60000 : gBoardBackoff * 2;
    gBoardRetryAt = millis() + gBoardBackoff;
    Serial.printf("拨号：失败，%u ms 后再试\n", (unsigned)gBoardBackoff);
    return;
  }
  client.setNoDelay(true);
  gBoard = client;
  gBoardBackoff = 2000;
  ++gBoardDials;
  Serial.printf("拨号：已连上中继（第 %u 次）\n", (unsigned)gBoardDials);
}



// ---------------------------------------------------------------- HTTP 台架

// 只做三件事：看一眼服务活着、取证书、对一段 32 字节摘要签名。
// 手机连上热点打开浏览器即可验证整条链路，PC 有没有无线网卡都不影响。
static void httpReply(WiFiClient &client, const char *body) {
  client.print("HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n");
  client.print("Connection: close\r\nCache-Control: no-store\r\n\r\n");
  client.print(body);
}

static void handleHttp() {
  WiFiClient client = httpServer.available();
  if (!client) return;

  String request = client.readStringUntil('\n');
  uint32_t guard = millis();
  while (client.available() && millis() - guard < 200) client.read();   // 丢掉请求头，够用就停

  int space = request.indexOf(' ');
  String path = (space > 0) ? request.substring(space + 1) : String("/");
  int tail = path.indexOf(' ');
  if (tail > 0) path = path.substring(0, tail);

  char body[1500];
  if (!gCertificateLength && !acquireCertificate()) {
    snprintf(body, sizeof(body), "证书还没取到，先发串口命令 c\n");
    httpReply(client, body);
  } else if (path == "/" || path == "/status") {
    snprintf(body, sizeof(body),
             "WLOC 签名服务器\n证书 %u 字节\n签名成功 %u 失败 %u 证书请求 %u\n"
             "GET /cert  取证书十六进制\nGET /sign/<64 位十六进制摘要>  取签名\n",
             (unsigned)gCertificateLength, (unsigned)gSignCount,
             (unsigned)gSignFail, (unsigned)gCertHits);
    httpReply(client, body);
  } else if (path == "/cert") {
    body[0] = 0;
    for (size_t index = 0; index < gCertificateLength && index * 2 + 2 < sizeof(body); ++index) {
      snprintf(body + index * 2, 3, "%02X", gCertificate[index]);
    }
    httpReply(client, body);
  } else if (path.startsWith("/sign/")) {
    String hex = path.substring(6);
    if (hex.length() != 64) {
      httpReply(client, "摘要必须是 64 位十六进制（32 字节）\n");
    } else {
      uint8_t digest[32];
      bool parsed = true;
      for (size_t index = 0; index < 32; ++index) {
        int value = 0;
        for (size_t digit = 0; digit < 2; ++digit) {
          char c = hex[index * 2 + digit];
          int nibble = (c >= '0' && c <= '9') ? c - '0'
                     : (c >= 'a' && c <= 'f') ? c - 'a' + 10
                     : (c >= 'A' && c <= 'F') ? c - 'A' + 10 : -1;
          if (nibble < 0) { parsed = false; break; }
          value = value * 16 + nibble;
        }
        if (!parsed) break;
        digest[index] = (uint8_t)value;
      }
      uint8_t signature[64];
      if (!parsed) {
        httpReply(client, "摘要里有非十六进制字符\n");
      } else if (!signDigest(digest, 32, signature)) {
        httpReply(client, "签名失败\n");
      } else {
        body[0] = 0;
        for (size_t index = 0; index < 64; ++index) snprintf(body + index * 2, 3, "%02X", signature[index]);
        httpReply(client, body);
      }
    }
  } else {
    httpReply(client, "不认识的路径\n");
  }

  delay(2);
  client.stop();
}

static void connectWiFi() {
  if (strcmp(WIFI_SSID, "WIFI_SSID") == 0) {
    // 没填路由器账号时自己开一个热点，方便台架上直接连上去测，不用先问 WiFi 密码。
    Serial.println("WIFI: 未配置，改开热点 WLOC-SIGN / wlocsign123");
    WiFi.softAP("WLOC-SIGN", "wlocsign123");
    gApMode = true;
    Serial.printf("WIFI: 热点 IP %s\n", WiFi.softAPIP().toString().c_str());
    server.begin();
    httpServer.begin();
    Serial.printf("TCP: 监听 %u\n", TCP_PORT);
    Serial.println("HTTP: 手机连 WLOC-SIGN 后开 http://192.168.4.1/");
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
    httpServer.begin();
    Serial.printf("TCP: 监听 %u\n", TCP_PORT);
    Serial.printf("HTTP: http://%s/\n", WiFi.localIP().toString().c_str());
  } else {
    // 绝不能在这里 disconnect(true)：那会把 STA 状态机停掉，之后 loop 里的重连全部无效，
    // 结果就是一次开机没连上路由器 -> 永久离线，只能断电（代码审查 P0）。
    Serial.println("WIFI: 首次没连上，转后台重连；先扫一遍 2.4G 方便核对名字/密码");
    WiFi.mode(WIFI_STA);
    delay(600);
    int found = -1;
    for (int attempt = 0; attempt < 3 && found < 0; ++attempt) {
      found = WiFi.scanNetworks();
      if (found < 0) { Serial.printf("WIFI: 第 %d 次扫描失败(%d)，重来\n", attempt + 1, found); delay(800); }
    }
    Serial.printf("WIFI: 2.4G 上扫到 %d 个网络\n", found);
    for (int index = 0; index < found; ++index) {
      Serial.printf("  [%d] \"%s\" RSSI=%d 信道=%d 加密=%d\n", index,
                    WiFi.SSID(index).c_str(), WiFi.RSSI(index), WiFi.channel(index),
                    (int)WiFi.encryptionType(index));
    }
    WiFi.scanDelete();
    WiFi.begin(WIFI_SSID, WIFI_PASS);
    gWifiRetryAt = millis() + 10000;
  }
}

// ---------------------------------------------------------------- 串口

static void handleSerial() {
  if (!Serial.available()) return;
  int command = Serial.read();
  if (command == 'i') {
    uint8_t selfTest = 0;
    bool ok = readSelfTest(&selfTest);
    Serial.printf("状态：IP=%s 证书=%u 字节 签名=%u 失败=%u 自检=%s%02X\n",
                  WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "-",
                  (unsigned)gCertificateLength, (unsigned)gSignCount, (unsigned)gSignFail,
                  ok ? "" : "读不到 ", selfTest);
    if (serverConfigured()) {
      Serial.printf("拨号：目标 %s:%u 已连=%s 次数=%u 退避=%u ms\n", SERVER_HOST, SERVER_PORT,
                    (gBoard && gBoard.connected()) ? "是" : "否", (unsigned)gBoardDials,
                    (unsigned)gBoardBackoff);
    } else {
      Serial.println("拨号：未配置（SERVER_HOST 为空），只做被动监听");
    }
  } else if (command == 'p') {
    uint8_t selfTest = 0;
    bool ok = readSelfTest(&selfTest);
    Serial.printf("自检：%s 0x40=%02X\n", ok ? "读到" : "失败", selfTest);
  } else if (command == 'd') {
    gBoard.stop();
    gBoardBackoff = 2000;
    gBoardRetryAt = 0;
    Serial.println("拨号：已强行断开，马上重拨");
  } else if (command == 'w') {
    // 连不上 WiFi 时先看这一行：2.4G 上到底能不能看见这个名字
    int found = WiFi.scanNetworks();
    Serial.printf("扫描：%d 个网络（本机只支持 2.4G）\n", found);
    for (int index = 0; index < found; ++index) {
      Serial.printf("  [%d] \"%s\" RSSI=%d 信道=%d 加密=%d\n", index,
                    WiFi.SSID(index).c_str(), WiFi.RSSI(index), WiFi.channel(index),
                    (int)WiFi.encryptionType(index));
    }
    WiFi.scanDelete();
  } else if (command == 'b') {
    busRecover();
    Serial.println("总线：已重铺");
  } else if (command == 'e') {
    // 电气层体检：先看两根线静止电平（外部上拉在不在、有没有被拉死），
    // 再按地址扫一遍，确认总线上到底有没有器件应答。
    Wire.end();
    pinMode(PIN_SDA, INPUT_PULLUP);
    pinMode(PIN_SCL, INPUT_PULLUP);
    delay(5);
    int sdaLevel = digitalRead(PIN_SDA);
    int sclLevel = digitalRead(PIN_SCL);
    Serial.printf("电平：SDA(IO%d)=%d SCL(IO%d)=%d（1=高，0=被拉低）\n",
                  PIN_SDA, sdaLevel, PIN_SCL, sclLevel);
    Wire.begin(PIN_SDA, PIN_SCL, I2C_HZ);
    delay(5);
    for (int clock = 0; clock < 2; ++clock) {
      Wire.setClock(clock == 0 ? 100000 : 50000);
      String found;
      for (uint8_t address = 0x08; address < 0x78; ++address) {
        Wire.beginTransmission(address);
        if (Wire.endTransmission(true) == 0) {
          found += " 0x";
          char hex[4];
          snprintf(hex, sizeof(hex), "%02X", address);
          found += hex;
        }
      }
      Serial.printf("扫描 %d Hz：%s\n", clock == 0 ? 100000 : 50000,
                    found.length() ? found.c_str() : "无器件应答");
    }
    Wire.setClock(I2C_HZ);
  } else if (command == 'c') {
    if (acquireCertificate()) {
      Serial.printf("证书：%u 字节 ", (unsigned)gCertificateLength);
      dumpBytes(gCertificate, 8);
      Serial.println();
    } else {
      Serial.println("证书：失败");
    }
  } else if (command == 's') {
    uint8_t digest[32];
    for (size_t index = 0; index < sizeof(digest); ++index) digest[index] = (uint8_t)(index * 7 + 1);
    uint8_t signature[64];
    uint32_t start = millis();
    bool ok = signDigest(digest, sizeof(digest), signature);
    Serial.printf("试签：%s 用时 %u ms\n", ok ? "成功" : "失败", (unsigned)(millis() - start));
    if (ok) { Serial.print("SIG_HEX:"); dumpBytes(signature, 64); Serial.println(); }
  }
}

// ---------------------------------------------------------------- 入口

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("=== ESP32-S3 签名服务器 ===");
  Serial.printf("I2C: SDA=IO%d SCL=IO%d %u Hz  芯片=0x%02X\n", PIN_SDA, PIN_SCL, (unsigned)I2C_HZ, CHIP_ADDR);

  Wire.begin(PIN_SDA, PIN_SCL, I2C_HZ);
  Wire.setTimeOut(50);

  // 上电第一件事就把证书收下：芯片刚醒时最听话，后面再取会麻烦。
  if (acquireCertificate()) {
    Serial.println("证书：已缓存");
  } else {
    Serial.println("证书：上电没取到，等第一次请求再试");
  }

  connectWiFi();
  Serial.println("就绪：i 状态 / p 自检 / c 证书 / s 试签 / b 总线恢复 / e 电气体检 / d 重拨");
}

void loop() {
  handleSerial();

  // 断线重连：WiFi 栈自己也会试，但它遇到 AP 不在、认证失败这类情况会停手，必须由我们定期踢一脚。
  if (!gApMode && WiFi.status() != WL_CONNECTED && (int32_t)(millis() - gWifiRetryAt) >= 0) {
    gWifiRetryAt = millis() + 10000;
    ++gWifiTries;
    Serial.printf("WIFI: 重连第 %u 次\n", (unsigned)gWifiTries);
    WiFi.reconnect();
  }

  // 拨出模式：连上就一直用同一条 TCP 服务请求，断了按指数退避重拨。
  if (serverConfigured() && WiFi.status() == WL_CONNECTED) {
    dialBoard();
    if (gBoard && gBoard.connected()) {
      if (!serveBoard(gBoard)) {
        Serial.println("拨号：链路异常，重拨");
        gBoard.stop();
        gBoardBackoff = 2000;
        gBoardRetryAt = millis() + 500;
      }
    } else if (gBoard) {
      Serial.println("拨号：连接已断，重拨");
      gBoard.stop();
      gBoardBackoff = 2000;
      gBoardRetryAt = millis() + 500;
    }
  }

  if (gApMode || WiFi.status() == WL_CONNECTED) {
    WiFiClient client = server.available();
    if (client) handleClient(client);
    handleHttp();
  }

  static uint32_t lastReport = 0;
  if (millis() - lastReport > 60000) {          // 一分钟一行心跳，方便看它有没有僵死
    lastReport = millis();
    Serial.printf("心跳：签名=%u 失败=%u 证书请求=%u WiFi=%d\n",
                  (unsigned)gSignCount, (unsigned)gSignFail, (unsigned)gCertHits,
                  (int)WiFi.status());
  }
}
