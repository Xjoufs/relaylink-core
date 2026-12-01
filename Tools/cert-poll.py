"""轮询式抓证书：每 3 秒发一次 r，直到读到非全零的 CERT_HEX 或超时。

用途：芯片上电后只有一次可读窗口，人工"拔线—插回"的时机对不上脚本就白跑。
这里一直发，用户什么时候断电重启，下一轮就能撞上新鲜状态。
每行同时写进 out/cert-poll.log 并立即 flush，方便外部边跑边看。

用法：python Tools/cert-poll.py COM3 115200 120
"""

import sys
import time

import serial

port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
baud = int(sys.argv[2]) if len(sys.argv) > 2 else 115200
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 120.0

deadline = time.time() + seconds
attempt = 0
log = open("E:/WLOC/cleanroom/out/cert-poll.log", "w", encoding="utf-8")


def emit(line):
    print(line, flush=True)
    log.write(line + "\n")
    log.flush()


while time.time() < deadline:
    try:
        handle = serial.Serial(port, baud, timeout=0.15)
    except Exception as error:
        emit("串口打不开（可能正在重枚举）：%s" % error)
        time.sleep(1.0)
        continue

    handle.setDTR(False)
    handle.setRTS(False)
    time.sleep(0.2)
    handle.reset_input_buffer()
    handle.write(b"r")
    handle.flush()

    buffer = bytearray()
    until = min(deadline, time.time() + 2.5)
    while time.time() < until:
        block = handle.read(512)
        if block:
            buffer.extend(block)
    handle.close()

    attempt += 1
    text = buffer.decode("utf-8", "replace")
    header = [line for line in text.splitlines() if line.startswith("CERT_")]
    summary = " | ".join(header[:3]) if header else "(没有 CERT_ 输出)"
    emit("[%d] %s" % (attempt, summary[:180]))

    hexline = ""
    for line in text.splitlines():
        if line.startswith("CERT_HEX:"):
            hexline = line.split(":", 1)[1].strip()
    if hexline and set(hexline) != {"0"}:
        emit("=== 抓到真数据（%d 字符）===" % len(hexline))
        emit(hexline)
        sys.exit(0)

    time.sleep(0.6)

emit("超时，没等到非零证书")
sys.exit(1)
