import math
x_pi = math.pi * 3000.0 / 180.0
def bd09_to_gcj02(bd_lon, bd_lat):
    x = bd_lon - 0.0065; y = bd_lat - 0.006
    z = math.sqrt(x*x + y*y) - 0.00002 * math.sin(y * x_pi)
    theta = math.atan2(y, x) - 0.000003 * math.cos(x * x_pi)
    return z * math.cos(theta), z * math.sin(theta)

def transform_lat(x, y):
    ret = -100.0 + 2.0*x + 3.0*y + 0.2*y*y + 0.1*x*y + 0.2*math.sqrt(abs(x))
    ret += (20.0*math.sin(6.0*x*math.pi) + 20.0*math.sin(2.0*x*math.pi)) * 2.0/3.0
    ret += (20.0*math.sin(y*math.pi) + 40.0*math.sin(y/3.0*math.pi)) * 2.0/3.0
    ret += (160.0*math.sin(y/12.0*math.pi) + 320*math.sin(y*math.pi/30.0)) * 2.0/3.0
    return ret

def transform_lon(x, y):
    ret = 300.0 + x + 2.0*y + 0.1*x*x + 0.1*x*y + 0.1*math.sqrt(abs(x))
    ret += (20.0*math.sin(6.0*x*math.pi) + 20.0*math.sin(2.0*x*math.pi)) * 2.0/3.0
    ret += (20.0*math.sin(x*math.pi) + 40.0*math.sin(x/3.0*math.pi)) * 2.0/3.0
    ret += (150.0*math.sin(x/12.0*math.pi) + 300.0*math.sin(x/30.0*math.pi)) * 2.0/3.0
    return ret

def gcj02_to_wgs84(lon, lat):
    dlat = transform_lat(lon-105.0, lat-35.0)
    dlon = transform_lon(lon-105.0, lat-35.0)
    radlat = lat/180.0*math.pi
    magic = math.sin(radlat); magic = 1 - 0.00669342162296594323*magic*magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat*180.0)/((6378245.0*(1-0.00669342162296594323))/(magic*sqrtmagic)*math.pi)
    dlon = (dlon*180.0)/(6378245.0/sqrtmagic*math.cos(radlat)*math.pi)
    return lon - dlon, lat - dlat

blon, blat = 113.33208, 23.201768
glon, glat = bd09_to_gcj02(blon, blat)
wlon, wlat = gcj02_to_wgs84(glon, glat)
print("GCJ02 %.6f,%.6f" % (glon, glat))
print("WGS84 %.6f,%.6f" % (wlon, wlat))
def dist(a,b):
    dy=(b[0]-a[0])*111320; dx=(b[1]-a[1])*111320*math.cos(math.radians(a[0])); return math.hypot(dx,dy)
print("到上海人民广场 %d m" % dist((wlat,wlon),(31.2304,121.4737)))
print("到广州站 %d m" % dist((wlat,wlon),(23.129110,113.264385)))
