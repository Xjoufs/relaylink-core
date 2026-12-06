import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

def rep(old, new):
    global s
    assert s.count(old) == 1, (old[:50], s.count(old))
    s = s.replace(old, new)

rep("""            running = true
            note("配件已挂载：\\(accessory.connectionIdentifier)")""",
    """            running = true
            note("配件已挂载：\\(accessory.connectionIdentifier)")
            // 保活必须从这一刻开始，而不是等认证通过：
            // 用户点完按钮就切地图，取证书/取签名会落在后台，没有保活直接被挂起。
            BackgroundAudioKeepAlive.shared.start { [weak self] line in self?.note(line) }""")

rep("""    // 一认证通过就要活下来：用户切到地图的瞬间本 App 会进后台，
    // 没有音频保活会被挂起，定位流立刻断，宿主就把蓝点收回去。
    BackgroundAudioKeepAlive.shared.start { [weak self] line in self?.note(line) }""",
    """    // 兜底：start() 幂等，保活其实在挂载成功时就已启动。
    BackgroundAudioKeepAlive.shared.start { [weak self] line in self?.note(line) }""")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
