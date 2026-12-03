import serial, time, sys

port = sys.argv[1] if len(sys.argv) > 1 else "COM3"
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 12.0

p = serial.Serial(port, 115200, timeout=0.2)
p.setDTR(False)
p.setRTS(False)
time.sleep(0.3)
end = time.time() + seconds
lines = []
while time.time() < end:
    raw = p.readline()
    if raw:
        lines.append(raw.decode("utf-8", "replace").rstrip())
p.close()
for line in lines[-40:]:
    print(line)
