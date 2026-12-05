import math
def tlat(x,y):
    r=-100.0+2.0*x+3.0*y+0.2*y*y+0.1*x*y+0.2*math.sqrt(abs(x))
    r+=(20.0*math.sin(6.0*x*math.pi)+20.0*math.sin(2.0*x*math.pi))*2.0/3.0
    r+=(20.0*math.sin(y*math.pi)+40.0*math.sin(y/3.0*math.pi))*2.0/3.0
    r+=(160.0*math.sin(y/12.0*math.pi)+320*math.sin(y*math.pi/30.0))*2.0/3.0
    return r
def tlon(x,y):
    r=300.0+x+2.0*y+0.1*x*x+0.1*x*y+0.1*math.sqrt(abs(x))
    r+=(20.0*math.sin(6.0*x*math.pi)+20.0*math.sin(2.0*x*math.pi))*2.0/3.0
    r+=(20.0*math.sin(x*math.pi)+40.0*math.sin(x/3.0*math.pi))*2.0/3.0
    r+=(150.0*math.sin(x/12.0*math.pi)+300.0*math.sin(x/30.0*math.pi))*2.0/3.0
    return r
def g2w(lon,lat):
    dlat=tlat(lon-105.0,lat-35.0); dlon=tlon(lon-105.0,lat-35.0)
    rad=lat/180.0*math.pi; m=math.sin(rad); m=1-0.00669342162296594323*m*m; s=math.sqrt(m)
    dlat=(dlat*180.0)/((6378245.0*(1-0.00669342162296594323))/(m*s)*math.pi)
    dlon=(dlon*180.0)/(6378245.0/s*math.cos(rad)*math.pi)
    return lon-dlon, lat-dlat
for name,lon,lat in [("中山大学南校园",113.2980,23.0967),("中山大学北门广场",113.2965,23.1013)]:
    w=g2w(lon,lat); print(f"{name}: WGS84 {w[1]:.6f},{w[0]:.6f}")
o=(23.198577,113.320081)
def dist(a,b):
    dy=(b[0]-a[0])*111320; dx=(b[1]-a[1])*111320*math.cos(math.radians(a[0])); return math.hypot(dx,dy)
w=g2w(113.2980,23.0967)
print("同和金铂 -> 中山大学 %.0f m" % dist(o,(w[1],w[0])))
