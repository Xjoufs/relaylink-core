import io

# ── AccessoryHandle：锁改递归（框架回调可能在 attach 的调用栈里重入）──────────
p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()
import re
m = re.search(r"final class AccessoryHandle[^{]*\{", s)
assert m, "AccessoryHandle 没找到"
seg = s[m.end():m.end() + 600]
if "NSRecursiveLock" not in seg:
    seg2 = seg.replace("NSLock()", "NSRecursiveLock()", 1)
    if seg2 == seg:
        # 没有显式 NSLock()，就补一行锁定义
        seg2 = "\n    /// 递归锁：框架回调可能在同一调用栈里再次进来（deliver 会在 attach 期间触发）。\n    private let lock = NSRecursiveLock()\n" + seg
    s = s[:m.end()] + seg2 + s[m.end() + 600:]
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("handle lock:", "NSRecursiveLock" in s[m.end():m.end()+700])
