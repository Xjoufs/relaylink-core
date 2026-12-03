import io

p = "Sources/RelayLinkApp/RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

old = """                let body = Array("RelayLink".utf8)
                send(SessionMessage.identificationInformation.rawValue, body: body)
                note("回识别信息 \\(body.count)B")"""
if old not in s:
    # 行首缩进可能不同，做一次宽松替换
    import re
    pat = re.compile(r"let body = Array\(\"RelayLink\"\.utf8\)\n(\s*)send\(SessionMessage\.identificationInformation\.rawValue, body: body\)\n(\s*)note\(\"回识别信息 \\\(body\.count\)B\"\)")
    m = pat.search(s)
    assert m, "识别回包那段没找到"
    s = s[:m.start()] + "let body = IAP2Payload.identification()\n" + m.group(1) + "send(SessionMessage.identificationInformation.rawValue, body: body)\n" + m.group(2) + "note(\"回识别信息 \\(body.count)B\")" + s[m.end():]
else:
    s = s.replace(old, """                let body = IAP2Payload.identification()
                send(SessionMessage.identificationInformation.rawValue, body: body)
                note("回识别信息 \\(body.count)B")""", 1)

old = """        let sentences = director.payload(at: Date(), jitter: &jitter)
        send(SessionMessage.locationInformation.rawValue, body: Array(sentences.joined(separator: "\\r\\n").utf8))"""
new = """        let sentences = director.payload(at: Date(), jitter: &jitter)
        // 定位信息也必须是参数编码，裸 NMEA 文本宿主认不出来。
        send(SessionMessage.locationInformation.rawValue, body: IAP2Payload.location(sentences: sentences))"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

old = """            note("发出空语句 \\(sentences.count) 条")
            return Array(sentences.joined(separator: "\\r\\n").utf8)"""
new = """            note("发出空语句 \\(sentences.count) 条")
            return IAP2Payload.location(sentences: sentences)"""
assert s.count(old) == 1
s = s.replace(old, new, 1)

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("payload wired")
