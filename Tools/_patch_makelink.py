import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
old = """        let link = IAP2Link { bytes in
            // write 在链路层锁内被调用，绝不能在这里同步做 XPC。
            self.ioQueue.async { handle.deliver(bytes) }
        }"""
new = """        // 只捕获队列与 handle，不捕获 self：这个闭包不是 MainActor 隔离的。
        let queue = ioQueue
        let link = IAP2Link { bytes in
            // write 在链路层锁内被调用，绝不能在这里同步做 XPC。
            queue.async { handle.deliver(bytes) }
        }"""
assert s.count(old) == 1
s = s.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
