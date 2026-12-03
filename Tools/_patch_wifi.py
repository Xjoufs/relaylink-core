import io, sys

p = r"firmware\esp32s3-signserver\esp32s3-signserver.ino"
s = io.open(p, encoding="utf-8").read()

# 1) 重连状态变量
old = 'static bool gApMode = false;            // 热点模式下 WiFi.status() 永远不是 WL_CONNECTED'
new = old + '\nstatic uint32_t gWifiRetryAt = 0;         // 断线重连的下一次时间点\nstatic uint32_t gWifiTries = 0;           // 重连次数，日志里看它有没有一直失败'
assert s.count(old) == 1
s = s.replace(old, new)

# 2) 首次连接失败不再走死路：扫一遍频段后继续留在 STA 模式等待重连
old = '''  } else {
    Serial.println("WIFI: 失败，TCP 服务不启动");
    // 连不上就地把 2.4G 扫一遍打出来：多半是名字拼写、5G 专网、或密码不对
    WiFi.disconnect(true);
    WiFi.mode(WIFI_STA);
    delay(600);'''
new = '''  } else {
    // 绝不能在这里 disconnect(true)：那会把 STA 状态机停掉，之后 loop 里的重连全部无效，
    // 结果就是一次开机没连上路由器 -> 永久离线，只能断电（代码审查 P0）。
    Serial.println("WIFI: 首次没连上，转后台重连；先扫一遍 2.4G 方便核对名字/密码");
    WiFi.mode(WIFI_STA);
    delay(600);'''
assert s.count(old) == 1
s = s.replace(old, new)

# 3) 扫描结束后补一次 begin，并设定重连时间点
old = '''    WiFi.scanDelete();
  }
}'''
new = '''    WiFi.scanDelete();
    WiFi.begin(WIFI_SSID, WIFI_PASS);
    gWifiRetryAt = millis() + 10000;
  }
}'''
assert s.count(old) == 1
s = s.replace(old, new)

# 4) loop 里按 10 秒节拍重连
old = '''void loop() {
  handleSerial();
'''
new = '''void loop() {
  handleSerial();

  // 断线重连：WiFi 栈自己也会试，但它遇到 AP 不在、认证失败这类情况会停手，必须由我们定期踢一脚。
  if (!gApMode && WiFi.status() != WL_CONNECTED && (int32_t)(millis() - gWifiRetryAt) >= 0) {
    gWifiRetryAt = millis() + 10000;
    ++gWifiTries;
    Serial.printf("WIFI: 重连第 %u 次\\n", (unsigned)gWifiTries);
    WiFi.reconnect();
  }
'''
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched")
