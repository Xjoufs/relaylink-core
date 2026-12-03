import io

p = r"Sources\RelayLinkApp\MapScreen.swift"
s = io.open(p, encoding="utf-8").read()

old = """struct ContentView: View {
    @ObservedObject var model: InjectionModel
"""
new = """struct ContentView: View {
    @ObservedObject var model: InjectionModel
    @Environment(\\.scenePhase) private var scenePhase
"""
assert s.count(old) == 1
s = s.replace(old, new)

old = """        .task {
            if !model.running, !model.attaching { await model.start() }
        }
    }"""
new = """        .task {
            if !model.running, !model.attaching { await model.start() }
        }
        // 进后台时系统会自己把常亮关掉，回前台必须补回来，否则一锁屏链路就断。
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { model.rearmScreenAwake() }
        }
    }"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
