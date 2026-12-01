// 最小串口验证：只验证"代码在跑 + 输出能到电脑"，不碰 I²C。
// 编译参数必须带 CDCOnBoot=cdc,USBMode=hwcdc，否则输出跑到 UART0 的 IO43 上。
void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println();
  Serial.println("serial-probe: boot");
}

void loop() {
  static uint32_t n = 0;
  Serial.printf("serial-probe: tick %u\n", (unsigned)++n);
  delay(1000);
}
