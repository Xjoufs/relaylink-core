import io
p = r"Sources\RelayLink\AccessoryBridge.swift"
lines = io.open(p, encoding="utf-8").read().split("\n")
# 1-based 402..442 -> index 401..441
assert "let connectionInfoDict" in lines[401], lines[401]
assert "}" in lines[441] and "setProperty" in lines[440], (lines[440], lines[441])
replacement = [
    "                            // 2026-12-05：不再写任何连接级/端点级配件信息。",
    "                            // Maps 崩溃原文 -[__NSArrayI isEqualToString:] 发生在",
    "                            // __convertIAPAccessoryToEAAccessory，说明写进去的字典里有该为字符串",
    "                            // 却放了数组的键（此处原先的 PPID 就是数组）。参照实现从不写这些属性，",
    "                            // 配件身份只由 0x1D01 识别信息描述。",
]
lines[401:442] = replacement
io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print("ok")
