import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

pairs = [
    ("return picked.map { RLXClassMethodCensus($0, methodLimit) }.joined(separator: \"\\n\")",
     "return picked.compactMap { RLXClassMethodCensus($0, methodLimit) }.joined(separator: \"\\n\")"),
    ("onTrace?(\"map endpoint->conn=\\(mappedConn.prefix(8)) ident=\\(mappedIdent)\")",
     "onTrace?(\"map endpoint->conn=\\(mappedConn.map { String($0.prefix(8)) } ?? \"nil\") "
     "ident=\\(mappedIdent.map { String($0.prefix(8)) } ?? \"nil\")\")"),
]
for old, new in pairs:
    n = s.count(old)
    print(n, old[:50])
    assert n == 1
    s = s.replace(old, new, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
