"""临时自检：用 cryptography 生成真签名，交叉验证 coprocessor-bench 里的纯 Python 验签。"""
import hashlib
import sys

sys.path.insert(0, "Tools")
import importlib.util

spec = importlib.util.spec_from_file_location("bench", "Tools/coprocessor-bench.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)

from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives import hashes

key = ec.generate_private_key(ec.SECP256R1())
numbers = key.public_key().public_numbers()
point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")

digest = hashlib.sha256(b"relaylink bench selftest").digest()
der = key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
r, s = utils.decode_dss_signature(der)
raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")

# 造一个形状正确的容器：SEQUENCE { BIT STRING(0x00 ‖ 0x04‖X‖Y) }
# BIT STRING 内容 = 1 字节 unused-bits + 65 字节点 = 66 = 0x42；外层 SEQUENCE = 2 + 66 = 68 = 0x44
blob = bytes([0x30, 0x44, 0x03, 0x42, 0x00]) + point

found = bench.find_public_point(blob)
assert found == point, f"公钥点没捞对：{found} != {point}"

assert bench.ecdsa_verify(point, digest, raw) is True, "正确签名没验过"

bad = bytearray(raw)
bad[0] ^= 0x01
assert bench.ecdsa_verify(point, digest, bytes(bad)) is False, "篡改 r 竟然验过了"

other = hashlib.sha256(b"different message").digest()
assert bench.ecdsa_verify(point, other, raw) is False, "换消息竟然验过了"

print("selftest: 公钥提取 + 验签 + 两条负例 全部符合预期")
print(f"  digest   {digest.hex()}")
print(f"  raw sig  {raw.hex()}")
