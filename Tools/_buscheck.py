import time, serial
p = serial.Serial("COM3", 115200, timeout=0.3)
time.sleep(2.5)
p.reset_input_buffer()
p.write(b"e\n"); time.sleep(3)
print(p.read(6000).decode("utf-8","replace").strip()[-1200:])
p.close()
