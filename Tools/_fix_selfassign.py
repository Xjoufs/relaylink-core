import io

p = "Sources/RelayLink/IAP2Link.swift"
s = io.open(p, encoding="utf-8").read()
a = "        var offer: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]\n        offer = offer\n"
b = "        let offer: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]\n"
c = "            var reply: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]\n            reply = reply\n"
d = "            let reply: [UInt8] = [1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2]\n"
before = s.count("offer = offer") + s.count("reply = reply")
s = s.replace(a, b, 1).replace(c, d, 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("self-assign removed:", before, "->", s.count("offer = offer") + s.count("reply = reply"))
