import sys, time, serial
p = serial.Serial("COM3", 115200, timeout=0.3)
time.sleep(0.3)
p.reset_input_buffer()
for cmd in (b"b", b"p", b"c", b"i"):
    p.write(cmd); p.write(b"\n"); time.sleep(1.5)
    out = p.read(4000).decode("utf-8", "replace")
    print("=== cmd", cmd.decode(), "===")
    print(out.strip()[-600:])
p.close()
