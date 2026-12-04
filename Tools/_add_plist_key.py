import io
p = r"E:\WLOC\cleanroom\project.yml"
s = io.open(p, encoding="utf-8").read()
old = "        NSLocationWhenInUseUsageDescription: 用于对比注入的定位流与系统真实定位。\n"
new = ("        NSLocationWhenInUseUsageDescription: 用于对比注入的定位流与系统真实定位。\n"
       "        NSLocationAlwaysAndWhenInUseUsageDescription: 后台保持定位订阅，用于对比注入的定位流与系统真实定位。\n")
assert old in s and "NSLocationAlwaysAndWhenInUseUsageDescription" not in s
io.open(p, "w", encoding="utf-8", newline="\n").write(s.replace(old, new, 1))
print("ok")
