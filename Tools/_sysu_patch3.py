import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
old = """            if total > 15_000 {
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
            } else if total > driftStepMeters {
                drifting = true
                currentDrift = start
                director.mode = .injecting(start)
                note("开始合成定位流（起点 \\(String(format: "%.5f,%.5f", start.latitude, start.longitude))，距目标 \\(Int(total)) 米，每拍推进 \\(Int(driftStepMeters)) 米）")
            } else {
                drifting = false
                director.mode = .injecting(target)
                note("开始合成定位流")
            }"""
new = """            if total > 15_000 {
                // 超出宿主容忍范围：只能逐拍逼近，否则必然被撤销订阅。
                drifting = true
                currentDrift = start
                director.mode = .injecting(start)
                note("目标距本机 \\(Int(total)) 米，超出 15 km；从起点逐拍逼近，每拍 \\(Int(driftStepMeters)) 米")
            } else {
                // 15 km 内直接落到目标点（与参考实现一致：不做漂移）。
                drifting = false
                director.mode = .injecting(target)
                note("开始合成定位流：直接落到目标 \\(String(format: "%.5f,%.5f", target.latitude, target.longitude))（距本机 \\(Int(total)) 米）")
            }"""
assert s.count(old) == 1
s = s.replace(old, new)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
