import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 投递时把"这条消息属于哪一代"一起带过来，跨 stop/start 的陈消息就不会串台
old = """        link.onMessage = { [weak self] message in
            Task { @MainActor in
                guard let self else { return }
                self.receive(message)
            }
        }"""
new = """        link.onMessage = { [weak self] message in
            // 带上投递时刻的代际：链路被重建/会话被停止之后才轮到执行的消息会被丢掉。
            let deliveredGeneration = generationToken.value
            Task { @MainActor in
                guard let self else { return }
                self.guardGeneration = deliveredGeneration
                self.receive(message)
            }
        }"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
