import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# [weak self] 逃逸闭包里必须显式写 self，否则编译失败（requires explicit use of 'self'）
old = """            let deliveredGeneration = generationToken.value"""
new = """            let deliveredGeneration = self?.generationToken.value ?? -1"""
assert s.count(old) == 1
s = s.replace(old, new)

# stop() 里把跨会话残留一并清掉
old = """        authFailures = 0
        linkWasEstablished = false
        readyTimeouts = 0"""
new = """        authFailures = 0
        linkWasEstablished = false
        readyTimeouts = 0
        guardGeneration = nil"""
assert s.count(old) == 1
s = s.replace(old, new)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
