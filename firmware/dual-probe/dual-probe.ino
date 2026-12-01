// 双通道探针：日志同时写
//   1) USB-Serial-JTAG（原生 USB 口 → COM4）        —— Serial
//   2) UART0（板上 CH340 → 那个标 UART/COM 的口）     —— uart0
// 哪条通看哪条；两条都通说明固件没问题，问题在读取端。
//
// 编译必须带 CDCOnBoot=cdc,USBMode=hwcdc（这样 Serial 才是 HWCDC）。
#include <HardwareSerial.h>

HardwareSerial uart0(0);  // UART0，S3 上默认 TX=GPIO43 / RX=GPIO44

static void logf(const char *format, ...) {
  char buffer[256];
  va_list arguments;
  va_start(arguments, format);
  vsnprintf(buffer, sizeof(buffer), format, arguments);
  va_end(arguments);

  Serial.print(buffer);  // USB-Serial-JTAG
  uart0.print(buffer);   // UART0 → CH340
}

void setup() {
  Serial.begin(115200);
  uart0.begin(115200, SERIAL_8N1, 43, 44);
  delay(600);

  logf("\n");
  logf("dual-probe: boot\n");
  logf("dual-probe: chip=%s rev=%d\n", ESP.getChipModel(), ESP.getChipRevision());
  logf("dual-probe: flash=%u MB psram=%u heap=%u\n",
       (unsigned)(ESP.getFlashChipSize() / (1024 * 1024)),
       (unsigned)ESP.getPsramSize(), (unsigned)ESP.getFreeHeap());
}

void loop() {
  static uint32_t ticks = 0;
  logf("dual-probe: tick %u heap=%u\n", (unsigned)++ticks, (unsigned)ESP.getFreeHeap());
  delay(1000);
}
