import math
exec(open(r"Tools\_bdconv.py", encoding="utf-8").read().split("blon, blat")[0])
for name, glon, glat in [("中山大学南校园", 113.2980, 23.0967), ("中山大学北门", 113.2972, 23.0995)]:
    wlon, wlat = gcj02_to_wgs84(glon, glat)
    print(f"{name} WGS84 {wlat:.6f},{wlon:.6f}")
o = (23.198577, 113.320081)
def d(a,b):
    dy=(b[0]-a[0])*111320; dx=(b[1]-a[1])*111320*math.cos(math.radians(a[0])); return math.hypot(dx,dy)
print("同和金铂 -> 中山大学南校园 %d m" % d(o, (23.0943, 113.2926)))
