import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 15 km 内直接落到目标点（与 Reloc 一致），超过才逐拍逼近
a = """            let total = Self.meters(from: start, to: target)
            if total > driftStepMeters {"""
b = """            let total = Self.meters(from: start, to: target)
            if total > 15_000 {
                // 超出宿主容忍范围：只能逐拍逼近，否则必然被撤销订阅。
                drifting = true
                currentDrift = start
                director.mode = .injecting(start)
                note("目标距本机 \\(Int(total)) 米，超出 15 km；从起点逐拍逼近，每拍 \\(Int(driftStepMeters)) 米")
            } else if total > 500 {
                // 15 km 内直接落到目标点（与参考实现一致：不做漂移）。
                drifting = false
                director.mode = .injecting(target)
                note("开始合成定位流：直接落到目标 \\(String(format: "%.5f,%.5f", target.latitude, target.longitude))（距本机 \\(Int(total)) 米）")
            } else if total > driftStepMeters {"""
assert s.count(a) == 1
s = s.replace(a, b)

# 2) 实验窗口 60 -> 150 秒
a2 = "        experimentRemaining = 60"
b2 = "        experimentRemaining = 150"
assert s.count(a2) == 1
s = s.replace(a2, b2)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched")
