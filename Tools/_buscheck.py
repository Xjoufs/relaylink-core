import time, serial
p = serial.Serial("COM3", 115200, timeout=0.4)
time.sleep(2)
p.reset_input_buffer()
for cmd in (b"e", b"c", b"p"):
    p.write(cmd + b"\n"); time.sleep(2.5)
    out = p.read(8000).decode("utf-8","replace")
    keep = [l for l in out.splitlines() if any(k in l for k in ("电平","扫描","证书","自检"))]
    print("== " + cmd.decode() + " ==")
    print("\n".join(keep[-6:]) if keep else out.strip()[-300:])
p.close()
