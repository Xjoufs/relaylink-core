import io
p = r"Sources\RelayLink\AccessoryBridge.swift"
lines = io.open(p, encoding="utf-8").read().split("\n")
assert "端点建好了还不够" in lines[397]
assert "写错了层" in lines[400]
del lines[397:401]
io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print("ok")
