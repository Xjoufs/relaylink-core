"""反复重开串口读取，用来对付"设备重新枚举"这种时序问题。

应用一启动，USB-Serial-JTAG 会重新初始化，Windows 那边 handle 可能指向已经作废的设备，
表现为"端口在、但永远读不到字节"。这里每 400 ms 重开一次，把重枚举窗口覆盖掉。

用法：python Tools/serial-hunt.py COM4 115200 12
"""

import sys
import time

import serial

port = sys.argv[1] if len(sys.argv) > 1 else "COM4"
baud = int(sys.argv[2]) if len(sys.argv) > 2 else 115200
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 12.0

deadline = time.time() + seconds
collected = bytearray()
opens = 0
errors = 0

while time.time() < deadline:
    try:
        handle = serial.Serial(port, baud, timeout=0.15)
        handle.setDTR(True)
        handle.setRTS(False)
        opens += 1
        until = min(deadline, time.time() + 0.6)
        while time.time() < until:
            block = handle.read(512)
            if block:
                collected.extend(block)
        handle.close()
    except Exception:
        errors += 1
        time.sleep(0.2)

print("重开 %d 次，失败 %d 次，收到 %d 字节" % (opens, errors, len(collected)))
if collected:
    sys.stdout.write(collected.decode("utf-8", "replace"))
