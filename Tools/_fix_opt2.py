import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

pairs = [
    ('onTrace?(RLXClassMethodCensus(NSStringFromClass(type(of: client) as AnyClass), 200))',
     'onTrace?(RLXClassMethodCensus(NSStringFromClass(type(of: client) as AnyClass), 200) ?? "nil")'),
    ('onTrace?(RLXClassMethodCensus(NSStringFromClass(type(of: serverObject) as AnyClass), 200))',
     'onTrace?(RLXClassMethodCensus(NSStringFromClass(type(of: serverObject) as AnyClass), 200) ?? "nil")'),
]
for old, new in pairs:
    assert s.count(old) == 1, old
    s = s.replace(old, new, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
