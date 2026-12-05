import plistlib, io
p = r"out\prefs\com.xjoufs.azazel.plist"
d = {"backendHost": "23.27.201.56", "backendPort": 9443, "originLat": 35.681236, "originLon": 139.767125}
io.open(p, "wb").write(plistlib.dumps(d))
print(d)
