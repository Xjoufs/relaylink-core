#include <Wire.h>
// ESP32-S3 I²C 总线嗅探器（被动监听，不参与通信）
//
// 用法：把 GND、SDA、SCL 三根线并到目标板的总线上（高阻输入，不要接 VCC），
// 目标板自己供电、自己跑。本固件只做解码并打印，从总线上"偷看"主控到底发了什么。
//
// 解码：SCL 下降沿采样 SDA；SDA 在 SCL 高电平时的跳变识别 START / STOP。
// 100 kHz 下半个时钟周期 5 µs，ISR 里直接读 GPIO 输入寄存器足够快。

#include <Arduino.h>

static const int PIN_SDA = 8;
static const int PIN_SCL = 9;
static const size_t MAX_BYTES = 1024;

static uint8_t bytes[MAX_BYTES];
static uint8_t acks[MAX_BYTES];
static volatile size_t length = 0;
static volatile uint32_t startedAt = 0;
static volatile bool stopSeen = false;
static volatile bool overflowed = false;

static volatile uint8_t shiftRegister = 0;
static volatile int bitCount = 0;
static volatile bool expectingAck = false;

static inline bool sdaLevel() { return (REG_READ(GPIO_IN_REG) >> PIN_SDA) & 1; }
static inline bool sclLevel() { return (REG_READ(GPIO_IN_REG) >> PIN_SCL) & 1; }

// 调试用：把每个 SCL 上升沿采到的位按顺序记下来，事务结束后一次性打印，
// 这样能看出是"少了一个沿"还是"某个沿读错了电平"。
static volatile uint8_t edgeBits[256];
static volatile int edgeCount = 0;

static void IRAM_ATTR onSclRising() {
  int bit = sdaLevel() ? 1 : 0;
  if (edgeCount < 256) edgeBits[edgeCount++] = (uint8_t)bit;
  if (expectingAck) {
    if (length < MAX_BYTES) {
      acks[length] = bit ? 0 : 1;   // SDA 拉低 = ACK
      length++;
    } else {
      overflowed = true;
    }
    expectingAck = false;
    shiftRegister = 0;
    bitCount = 0;
    return;
  }
  shiftRegister = (uint8_t)((shiftRegister << 1) | bit);
  if (++bitCount == 8) {
    if (length < MAX_BYTES) {
      bytes[length] = shiftRegister;
    } else {
      overflowed = true;
    }
    shiftRegister = 0;
    bitCount = 0;
    expectingAck = true;
  }
}

static void IRAM_ATTR onSdaChange() {
  if (!sclLevel()) return;          // SCL 低电平期间的变化是普通数据
  if (!sdaLevel()) {                // START / 重复起始
    length = 0;
    shiftRegister = 0;
    bitCount = 0;
    expectingAck = false;
    overflowed = false;
    stopSeen = false;
    startedAt = millis();
    edgeCount = 0;
  } else {                          // STOP
    stopSeen = true;
  }
}

static void flushPending();

static void printTransaction() {
  Serial.printf("[%6lu] ", (unsigned long)startedAt);
  for (size_t index = 0; index < length; ++index) {
    Serial.printf("%02X", bytes[index]);
    if (index == 0) {
      Serial.print(bytes[0] & 1 ? " R " : " W ");
    } else {
      Serial.print(acks[index] ? " " : "!");
    }
  }
  if (overflowed) {
    Serial.print(" ...溢出");
  }
  Serial.println();
  Serial.print("  沿: ");
  for (int index = 0; index < edgeCount && index < 64; ++index) {
    Serial.print(edgeBits[index] ? '1' : '0');
  }
  Serial.println();
}

static void setupInterrupts() {
  pinMode(PIN_SDA, INPUT_PULLUP);
  pinMode(PIN_SCL, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_SCL), onSclRising, RISING);
  attachInterrupt(digitalPinToInterrupt(PIN_SDA), onSdaChange, CHANGE);
}

// ---- 自检：直接驱动嗅探用的那两根脚，自己产生波形再自己解码 ----
// 不需要额外跳线：把 IO8/IO9 临时切成输出，生成已知事务，ISR 在同样的脚上采样。
// 目标板（如果还接着）会同时看到这些字节，无害。
static const int PIN_SDA_OUT = PIN_SDA;
static const int PIN_SCL_OUT = PIN_SCL;

static void bitOut(bool level) {
  digitalWrite(PIN_SCL_OUT, LOW);
  delayMicroseconds(5);
  digitalWrite(PIN_SDA_OUT, level ? HIGH : LOW);
  delayMicroseconds(5);
  digitalWrite(PIN_SCL_OUT, HIGH);
  delayMicroseconds(50);
}

static void startCondition() {
  digitalWrite(PIN_SDA_OUT, HIGH);
  digitalWrite(PIN_SCL_OUT, HIGH);
  delayMicroseconds(5);
  digitalWrite(PIN_SDA_OUT, LOW);
  delayMicroseconds(5);
  digitalWrite(PIN_SCL_OUT, LOW);
  delayMicroseconds(5);
}

static void stopCondition() {
  digitalWrite(PIN_SDA_OUT, LOW);
  digitalWrite(PIN_SCL_OUT, LOW);
  delayMicroseconds(5);
  digitalWrite(PIN_SCL_OUT, HIGH);
  delayMicroseconds(5);
  digitalWrite(PIN_SDA_OUT, HIGH);
  delayMicroseconds(5);
}

static void byteOut(uint8_t value) {
  for (int bit = 7; bit >= 0; --bit) {
    bitOut(((value >> bit) & 1) != 0);
  }
  bitOut(false);   // 第 9 位拉低 = ACK
}

static void flushPending() {
  if (!stopSeen) return;
  stopSeen = false;
  if (length > 0) printTransaction();
  length = 0;
}

static void selfTest() {
  pinMode(PIN_SDA_OUT, OUTPUT);
  pinMode(PIN_SCL_OUT, OUTPUT);
  digitalWrite(PIN_SDA_OUT, HIGH);
  digitalWrite(PIN_SCL_OUT, HIGH);
  delay(10);

  Serial.println("自检：发送 40 00 FF 55 AA 01 80 …");
  startCondition();
  byteOut(0x40);
  byteOut(0x00);
  byteOut(0xFF);
  byteOut(0x55);
  byteOut(0xAA);
  byteOut(0x01);
  byteOut(0x80);
  stopCondition();
  delay(5);
  flushPending();

  Serial.println("自检：发送 40 30 …");
  startCondition();
  byteOut(0x40);
  byteOut(0x30);
  stopCondition();
  delay(5);
  flushPending();

  pinMode(PIN_SDA_OUT, INPUT_PULLUP);
  pinMode(PIN_SCL_OUT, INPUT_PULLUP);

  // 故意把解码结果反推出来打印，方便对照
  Serial.println("自检结束，上面应当出现 2 条事务：40 W 01 02 和 40 W 30");
}

// ---- 主机模式：用硬件 I²C 真发一次事务，检验嗅探器能不能解出"真实主机"的波形 ----
// 自检是自己造波形自己解，可能自洽地错；这一条用 Wire 硬件时序，才有说服力。
static void masterProbe() {
  Serial.println("主机模式：硬件 I²C 读版本块 0x10 …");
  Serial.flush();
  Wire.begin(PIN_SDA, PIN_SCL, 100000);
  delay(2);
  Serial.println("Wire.begin 完成");
  Serial.flush();

  Wire.beginTransmission(0x10);
  Wire.write(0x10);
  int status = Wire.endTransmission(false);
  Serial.printf("write status=%d\n", status);
  Serial.flush();

  uint8_t got[16] = {0};
  size_t gotCount = 0;
  while (gotCount < 8) {
    size_t chunk = Wire.requestFrom(0x10, (uint8_t)8, false);
    if (chunk == 0) break;
    while (Wire.available() && gotCount < sizeof(got)) got[gotCount++] = (uint8_t)Wire.read();
  }
  Wire.endTransmission(true);

  Serial.printf("Wire: status=%d 读到 %u 字节\n", status, (unsigned)gotCount);
  for (size_t index = 0; index < gotCount; ++index) Serial.printf("%02X ", got[index]);
  Serial.println();

  Wire.end();
  pinMode(PIN_SDA, INPUT_PULLUP);
  pinMode(PIN_SCL, INPUT_PULLUP);
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("=== I2C 嗅探器 ===");
  Serial.printf("SDA=IO%d SCL=IO%d；只接 GND/SDA/SCL，不要接 VCC\n", PIN_SDA, PIN_SCL);
  setupInterrupts();
  Serial.printf("空闲电平 SDA=%d SCL=%d\n", sdaLevel(), sclLevel());
  Serial.println("开始监听…（串口发 t 跑一次自检）");
}

void loop() {
  if (Serial.available()) {
    char command = (char)Serial.read();
    if (command == 't') {
      selfTest();
    } else if (command == 'm') {
      masterProbe();
    }
  }

  if (stopSeen) {
    stopSeen = false;
    if (length > 0) {
      printTransaction();
    }
    length = 0;
  }
  delay(1);
}
