"""判断 ESP32-S3 到底有没有跑应用固件。

手法：先正常复位（DTR 高 = GPIO0 高 → 从 flash 启动），等 2 秒让应用跑起来，
再切到下载模式复位（DTR 低 = GPIO0 低），读 ROM 打的 `Saved PC`：

  Saved PC:0x4037xxxx / 0x420xxxxx（flash 映射区）→ 应用在跑
  Saved PC:0x4004xxxx（ROM）                      → 应用没跑/已崩

用法：python Tools/boot-probe.py COM4 115200
"""

import re
import sys
import time

import serial

port = sys.argv[1] if len(sys.argv) > 1 else "COM4"
baud = int(sys.argv[2]) if len(sys.argv) > 2 else 115200


def pulse(handle, dtr, rts_ms_low=120, settle_ms=250):
    handle.setDTR(dtr)
    handle.setRTS(True)
    time.sleep(rts_ms_low / 1000.0)
    handle.setRTS(False)
    time.sleep(settle_ms / 1000.0)


def drain(handle, seconds):
    deadline = time.time() + seconds
    chunks = []
    while time.time() < deadline:
        block = handle.read(256)
        if block:
            chunks.append(block)
    return b"".join(chunks)


handle = serial.Serial(port, baud, timeout=0.1)

# 1) 正常启动
pulse(handle, dtr=True, settle_ms=2200)

# 2) 切下载模式，拿 Saved PC
handle.reset_input_buffer()
pulse(handle, dtr=False, settle_ms=400)
banner = drain(handle, 2.0)
handle.close()

text = banner.decode("utf-8", "replace")
if not text.strip():
    print("(下载模式也没有输出，说明复位线没起作用)")
    raise SystemExit(1)

for line in text.splitlines():
    if line.strip():
        print(line.strip())

match = re.search(r"Saved PC:(0x[0-9a-fA-F]+)", text)
if match:
    pc = int(match.group(1), 16)
    running = pc >= 0x42000000 or 0x40370000 <= pc < 0x40400000
    print("\n判读：Saved PC=%s → %s" % (match.group(1), "应用在执行" if running else "停在 ROM（应用没跑）"))
