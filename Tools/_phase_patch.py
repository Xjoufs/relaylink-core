import io
p = r"Sources\RelayLinkApp\MapScreen.swift"
s = io.open(p, encoding="utf-8").read()
old = """        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                
                model.rearmScreenAwake()
            }
        }"""
new = """        .onChange(of: scenePhase) { _, phase in
            model.noteScenePhase(phase)
            if phase == .active {
                model.rearmScreenAwake()
            }
        }"""
assert s.count(old) == 1
s = s.replace(old, new)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)

p2 = r"Sources\RelayLinkApp\RelayLinkApp.swift"
t = io.open(p2, encoding="utf-8").read()
anchor = """    private var experimentTask: Task<Void, Never>?"""
assert t.count(anchor) >= 1
add = """    /// 前后台切换是"流突然停掉"的第一嫌疑，必须留证据。
    func noteScenePhase(_ phase: ScenePhase) {
        switch phase {
        case .active: note("前后台：进入前台")
        case .inactive: note("前后台：inactive")
        case .background: note("前后台：进入后台")
        @unknown default: note("前后台：未知状态")
        }
    }

"""
if "func noteScenePhase" not in t:
    t = t.replace(anchor, add + anchor, 1)
io.open(p2, "w", encoding="utf-8", newline="\n").write(t)
print("ok")
