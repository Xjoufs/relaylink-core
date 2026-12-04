import re, pathlib, sys

app = pathlib.Path(r"Sources\RelayLinkApp\RelayLinkApp.swift")
src = app.read_text(encoding="utf-8")
orig = src

# 1) 删掉整段 CoreLocation 保活（从 tick 注释后的 keepAlive 声明开始，到 scheduleReattach 之前）
start = src.index("    private let keepAlive = CLLocationManager()")
end = src.index("    /// 拆掉当前挂载并重新挂一次。")
src = src[:start] + src[end:]

# 2) 删掉代理扩展（文件末尾）
i = src.find("extension InjectionModel: CLLocationManagerDelegate {")
if i != -1:
    src = src[:i].rstrip() + "\n"

# 3) import CoreLocation 不再需要
src = src.replace("import CoreLocation\n", "")

# 4) ready 分支：不再启动保活/升级，改为提示用户去开地图
src = src.replace(
    """            if session.phase == .ready {
                startKeepAlive()
                scheduleSubscriptionEscalation()
            } else {
                escalationTask?.cancel()
                escalationTask = nil
            }""",
    """            if session.phase == .ready {
                note("已认证；请打开地图点定位，让系统向本配件要坐标")
            }""",
)

# 5) stop() 里的 stopKeepAlive
src = re.sub(r"\n *if userInitiated \{[^}]*stopKeepAlive\(\)[^}]*\}", "", src)
src = src.replace("stopKeepAlive()\n", "")
src = src.replace("resumeKeepAliveIfNeeded()\n", "")

# 6) 清掉残留的 keepAlive/escalation 引用
for pat in [
    r" *keepAliveReady = false\n",
    r" *escalationReconnected = false\n",
    r" *lastFixKey = \"\"\n",
    r" *escalationTask\?\.cancel\(\)\n",
    r" *escalationTask = nil\n",
]:
    src = re.sub(pat, "", src)

app.write_text(src, encoding="utf-8")
print("剩余 CLLocation 引用：", src.count("CLLocation"), "keepAlive：", src.count("keepAlive"), "escalation：", src.count("escalation"))

m = pathlib.Path(r"Sources\RelayLinkApp\MapScreen.swift")
t = m.read_text(encoding="utf-8")
t = t.replace("model.resumeKeepAliveIfNeeded()", "")
m.write_text(t, encoding="utf-8")
print("MapScreen 剩余 resume 引用：", t.count("resumeKeepAliveIfNeeded"))
