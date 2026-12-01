"""往串口发一串字符，再把之后的输出读回来。

用法：python Tools/serial-send.py COM3 115200 r 12
      python Tools/serial-send.py COM3 115200 "r\n" 8
"""

import sys
import time

import serial

port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
baud = int(sys.argv[2]) if len(sys.argv) > 2 else 115200
payload = sys.argv[3] if len(sys.argv) > 3 else "r"
seconds = float(sys.argv[4]) if len(sys.argv) > 4 else 10.0

handle = serial.Serial(port, baud, timeout=0.15)
handle.setDTR(False)
handle.setRTS(False)
time.sleep(0.4)
handle.write(payload.encode("utf-8"))
handle.flush()

deadline = time.time() + seconds
chunks = []
while time.time() < deadline:
    block = handle.read(512)
    if block:
        chunks.append(block)
handle.close()

data = b"".join(chunks)
if not data:
    print("(没有回话)")
else:
    sys.stdout.write(data.decode("utf-8", "replace"))
    print("\n--- %d 字节 ---" % len(data))
