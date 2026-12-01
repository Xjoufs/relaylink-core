"""读 ESP32-S3 的 USB-Serial-JTAG（COM4）：先复位，再读 8 秒。

pyserial 直接 setDTR/setRTS，触发 CDC 的复位语义（与 esptool 一致）：
  DTR=False + RTS=True  → 拉低 EN（复位）
  DTR=False + RTS=False → 放开
再打开 DTR 表示"终端已连接"。
"""

import sys
import time

import serial

port = sys.argv[1] if len(sys.argv) > 1 else "COM4"
baud = int(sys.argv[2]) if len(sys.argv) > 2 else 115200
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 8.0

handle = serial.Serial(port, baud, timeout=0.2)
if "--plain" in sys.argv:
    # 只读，不动复位线：适合先用 esptool 复位过、只想看启动输出。
    handle.setDTR(True)
    handle.setRTS(False)
elif "--reset" in sys.argv:
    # USB-Serial-JTAG 的线语义：DTR→GPIO0（False = 下载模式），RTS→EN（True = 复位）。
    # 正常启动 = DTR 保持高（GPIO0 高），RTS 脉冲一下。
    handle.setDTR(True)
    time.sleep(0.05)
    handle.setRTS(True)
    time.sleep(0.12)
    handle.setRTS(False)
else:
    handle.setDTR(False)
    handle.setRTS(True)
    time.sleep(0.15)
    handle.setRTS(False)
    time.sleep(0.25)
    handle.setDTR(True)

deadline = time.time() + seconds
chunks = []
while time.time() < deadline:
    block = handle.read(512)
    if block:
        chunks.append(block)
handle.close()

payload = b"".join(chunks)
if not payload:
    print("(没有收到任何字节)")
else:
    sys.stdout.write(payload.decode("utf-8", "replace"))
    print("\n--- %d 字节 ---" % len(payload))
