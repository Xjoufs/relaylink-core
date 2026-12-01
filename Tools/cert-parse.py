"""把 ESP32 串口吐出来的 CERT_HEX 还原成 PKCS#7，解析证书链与公钥点。

用法：python Tools/cert-parse.py out/cert-full.txt
"""

import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs7

source = Path(sys.argv[1] if len(sys.argv) > 1 else "E:/WLOC/cleanroom/out/cert-full.txt")
text = source.read_text(encoding="utf-8", errors="replace")

hexline = ""
for line in text.splitlines():
    if line.startswith("CERT_HEX:"):
        hexline = line.split(":", 1)[1].strip()

if not hexline:
    raise SystemExit("没找到 CERT_HEX")

raw = bytes.fromhex(hexline)
print("串口字节数：%d" % len(raw))

declared = (raw[0] << 8) | raw[1]
print("长度前缀：%d（0x%04X）" % (declared, declared))

body = raw[2:2 + declared]
print("载荷字节数：%d" % len(body))
print("首四字节：%s" % body[:4].hex(" "))

destination = Path("E:/WLOC/cleanroom/out/cert.p7b")
destination.write_bytes(body)
print("已写出：%s" % destination)

certificates = pkcs7.load_der_pkcs7_certificates(body)
print("证书链长度：%d" % len(certificates))
for index, certificate in enumerate(certificates):
    print("\n--- 证书 %d ---" % index)
    print("  主体：%s" % certificate.subject.rfc4514_string())
    print("  签发：%s" % certificate.issuer.rfc4514_string())
    print("  序列号：%X" % certificate.serial_number)
    print("  有效期：%s → %s" % (certificate.not_valid_before_utc, certificate.not_valid_after_utc))
    key = certificate.public_key()
    try:
        numbers = key.public_numbers()
        print("  公钥类型：%s" % key.curve.name)
        print("  公钥点 X：%064X" % numbers.x)
        print("  公钥点 Y：%064X" % numbers.y)
        encoded = key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        print("  公钥点（未压缩，%d 字节）：%s" % (len(encoded), encoded.hex()))
    except Exception as error:
        print("  公钥解析失败：%s" % error)
