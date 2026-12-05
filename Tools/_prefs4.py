import plistlib, io
d = {"backendHost": "23.27.201.56", "backendPort": 9443, "originLat": 23.198577, "originLon": 113.320081}
io.open(r"out\prefs\com.xjoufs.azazel.plist","wb").write(plistlib.dumps(d))
print(d)
