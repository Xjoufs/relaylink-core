import io

p = "Sources/RelayLinkApp/MapScreen.swift"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, why):
    global s
    assert s.count(old) == 1, why
    s = s.replace(old, new, 1)

sub("            if !model.running { await model.start() }",
    "            if !model.running, !model.attaching { await model.start() }", "task guard")
sub("        .disabled(model.running)",
    "        .disabled(model.running || model.attaching)", "start disabled")
sub("        .disabled(!model.running)",
    "        // 挂载期间也要能停：扫参数要几百次框架调用，卡住时只能靠这个按钮。\n        .disabled(!model.running && !model.attaching)", "stop disabled")
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("mapscreen patched")
