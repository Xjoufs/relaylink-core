import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
a = "@Published var target = Position(latitude: 31.230_400, longitude: 121.473_700, altitude: 12.0)"
b = "@Published var target = Position(latitude: 23.099_353, longitude: 113.292_631, altitude: 12.0)"
assert s.count(a) == 1
s = s.replace(a, b)
a2 = '@Published var placeName: String = "上海（默认）"'
b2 = '@Published var placeName: String = "中山大学（默认）"'
assert s.count(a2) == 1
s = s.replace(a2, b2)
a3 = "private var driftStepMeters: Double = 8_000"
b3 = "private var driftStepMeters: Double = 4_000"
assert s.count(a3) == 1
s = s.replace(a3, b3)
a4 = "/// 注入目标。地图上点一下就能改；没选过时用上海兜底，免得流程缺参数。"
b4 = "/// 注入目标。地图上点一下就能改；默认中山大学（距本机真实位置约 11.4 km，在 15 km 判据内）。"
assert s.count(a4) == 1
s = s.replace(a4, b4)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
