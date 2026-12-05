import math
def d(a,b):
    dy=(b[0]-a[0])*111320
    dx=(b[1]-a[1])*111320*math.cos(math.radians(a[0]))
    return math.hypot(dx,dy)
o=(23.129110,113.264385)
for name,p in [("广州塔",(23.106600,113.324500)),("天河体育中心",(23.135900,113.324700)),("上海人民广场",(31.230400,121.473700))]:
    print(f"{name}: {int(d(o,p))} m")
