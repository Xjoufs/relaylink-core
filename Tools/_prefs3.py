import plistlib, io
p = r"out\prefs\com.xjoufs.azazel.plist"
d = {"backendHost": "23.27.201.56", "backendPort": 9443,
     "originLat": 23.129110, "originLon": 113.264385}
io.open(p, "wb").write(plistlib.dumps(d))
print(d)
