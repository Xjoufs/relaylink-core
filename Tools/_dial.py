import time, serial
p = serial.Serial("COM3", 115200, timeout=0.5)
time.sleep(2); p.reset_input_buffer()
p.write(b"d\n"); time.sleep(4)
out = p.read(6000).decode("utf-8","replace")
print("\n".join([l for l in out.splitlines() if any(k in l for k in ("拨号","WIFI","中继","证书","池"))][-6:]))
p.close()
