import io
p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
s = s.replace("if bytes.count >= 6, bytes[0...4] == [0xFF, 0x55, 0x02, 0x00, 0xEE], bytes[5] == 0x11 {",
              "if bytes.count >= 6, Array(bytes.prefix(5)) == [0xFF, 0x55, 0x02, 0x00, 0xEE], bytes[5] == 0x11 {", 1)
s = s.replace("handle?.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])",
              "handle.deliver([0xFF, 0x55, 0x02, 0x00, 0xEE, 0x10])", 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
