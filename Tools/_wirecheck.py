"""按 IAP2Link.swift 的算法独立实现一遍编码，用来核对字节与校验。

只做算术，不联网、不写文件；输出 SYN 包与一条控制消息的十六进制。
"""


def zero_sum(bs):
    return (256 - (sum(bs) & 0xFF)) & 0xFF


def encode_packet(flags, seq, ack, session, payload=b""):
    total = 9 + len(payload) + (1 if payload else 0)
    assert total <= 4096 and total != 10, total
    head = [0xFF, 0x5A, (total >> 8) & 0xFF, total & 0xFF, flags, seq, ack, session]
    head.append(zero_sum(head))
    out = head + list(payload)
    if payload:
        out.append(zero_sum(payload))
    return bytes(out)


def encode_message(ident, body=b""):
    total = len(body) + 6
    return bytes([0x40, 0x40, (total >> 8) & 0xFF, total & 0xFF, (ident >> 8) & 0xFF, ident & 0xFF]) + body


offer = bytes([1, 1, 0x10, 0x00, 0x07, 0xD0, 0x00, 0x16, 5, 1, 1, 0, 2])
syn = encode_packet(0x80, 1, 0, 0, offer)
print("SYN      :", syn.hex(" ").upper())
print("  总长字段:", int.from_bytes(syn[2:4], "big"), "实际:", len(syn), "整段和&0xFF:", sum(syn) & 0xFF)
print("  头校验  :", (sum(syn[:8]) + syn[8]) & 0xFF, "（必须为 0）")
print("  负载校验:", (sum(syn[9:-1]) + syn[-1]) & 0xFF, "（必须为 0）")

ack = encode_packet(0x40, 1, 1, 0)
print("ACK      :", ack.hex(" ").upper(), " 长度", len(ack), " 和", sum(ack) & 0xFF)

ident = encode_message(0x1D01, b"RelayLink")
print("消息1D01 :", ident.hex(" ").upper(), " 长度字段", int.from_bytes(ident[2:4], "big"), "实际", len(ident))

chunk = ident
data = encode_packet(0x40, 2, 1, 1, chunk)
print("数据包   :", data.hex(" ").upper(), " 长度字段", int.from_bytes(data[2:4], "big"), "实际", len(data))
print("  整段和  :", sum(data) & 0xFF, " 头校验和:", (sum(data[:8]) + data[8]) & 0xFF)
