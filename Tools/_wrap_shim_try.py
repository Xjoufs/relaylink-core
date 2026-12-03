import io, re

p = "Sources/RelayShim/TransportShim.m"
src = io.open(p, encoding="utf-8").read()
lines = src.split("\n")

# 1) 找出所有 FOUNDATION_EXPORT 函数定义：签名行 + 结尾在列 0 的 "}"
starts = []
for i, line in enumerate(lines):
    if line.startswith("FOUNDATION_EXPORT"):
        # 函数名是签名里最后一个 "RLX..." 标识符
        m = re.findall(r"\b(RLX[A-Za-z0-9_]+)\s*\(", line)
        if not m:
            continue
        name = m[-1]
        # 返回类型：去掉 FOUNDATION_EXPORT 与函数名之后剩下的部分
        head = line[len("FOUNDATION_EXPORT"):line.index(name)]
        ret = head.replace("*", " ").strip()
        starts.append((i, name, ret))

# 2) 从签名行往下找第一个顶格 "}"（函数体结束）
def body_end(start):
    i = start
    while i < len(lines):
        if lines[i] == "}":
            return i
        i += 1
    return None

wrapped = 0
# 从后往前改，避免行号错位
for start, name, ret in reversed(starts):
    # 跳过已经有 @try 的（之前手工包过两个）
    window = "\n".join(lines[start:start + 12])
    if "@try" in window:
        continue
    end = body_end(start)
    if end is None:
        print("!! 找不到函数体结尾:", name)
        continue
    # 签名行可能是多行（参数换行）：找到第一个 "{" 独在行尾的那一行
    open_idx = None
    for j in range(start, end):
        if lines[j].rstrip().endswith("{"):
            open_idx = j
            break
    if open_idx is None:
        print("!! 找不到左花括号:", name)
        continue
    default = "nil" if ("id" in ret or "NSString" in ret or "NSArray" in ret or "Class" in ret) else ("NO" if "BOOL" in ret else None)
    indent = "    "
    body = lines[open_idx + 1:end]
    inner = [indent + l if l.strip() else l for l in body]
    catch = [
        "    } @catch (NSException *exception) {",
        f'        NSLog(@"[RelayShim] {name} 抛了 %@: %@", exception.name, exception.reason);',
    ]
    if default is not None:
        catch.append(f"        return {default};")
    catch.append("    }")
    new_block = [lines[open_idx], "    @try {"] + inner + catch + [lines[end]]
    lines[open_idx:end + 1] = new_block
    wrapped += 1

# 3) handler block 静态强持有（框架若是 assign 式保存，首次回调就是野指针）
if "RLXHandlerStore" not in "\n".join(lines):
    anchor = '#import "TransportShim.h"'
    idx = next(i for i, l in enumerate(lines) if l.startswith(anchor))
    store = [
        "",
        "// 框架可能只做 assign 式保存：block 必须由我们一直强持有到端点销毁。",
        "static NSMutableDictionary<NSString *, id> *RLXHandlerStore(void)",
        "{",
        "    static NSMutableDictionary<NSString *, id> *store = nil;",
        "    static dispatch_once_t once;",
        "    dispatch_once(&once, ^{ store = [NSMutableDictionary dictionary]; });",
        "    return store;",
        "}",
        "",
    ]
    lines[idx + 1:idx + 1] = store

out = "\n".join(lines)
io.open(p, "w", encoding="utf-8", newline="\n").write(out)
print("wrapped functions:", wrapped)
