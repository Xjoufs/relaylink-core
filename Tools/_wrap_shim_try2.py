import io, re

p = "Sources/RelayShim/TransportShim.m"
lines = io.open(p, encoding="utf-8").read().split("\n")

# 函数定义：行首是返回类型，行内出现 "RLX名字(" 且以 "{" 结尾
pat = re.compile(r"^(?P<ret>(?:static\s+)?[A-Za-z_][A-Za-z0-9_ <>,*]*?)\s*(?P<name>RLX[A-Za-z0-9_]+)\s*\(")
starts = []
for i, line in enumerate(lines):
    m = pat.match(line)
    if m and line.rstrip().endswith("{"):
        starts.append((i, m.group("name"), m.group("ret").strip()))

def body_end(start):
    for i in range(start + 1, len(lines)):
        if lines[i] == "}":
            return i
    return None

wrapped = []
for start, name, ret in reversed(starts):
    end = body_end(start)
    if end is None:
        print("!! 无结尾", name)
        continue
    block = lines[start:end]
    if any("@try" in l for l in block):
        continue
    if name == "RLXHandlerStore":
        continue
    default = None
    if "BOOL" in ret:
        default = "NO"
    elif ret.startswith("void"):
        default = None
    else:
        default = "nil"
    body = [("    " + l if l.strip() else l) for l in lines[start + 1:end]]
    catch = [f'    }} @catch (NSException *exception) {{',
             f'        NSLog(@"[RelayShim] {name} 抛了 %@: %@", exception.name, exception.reason);']
    if default is not None:
        catch.append(f"        return {default};")
    catch.append("    }")
    lines[start:end + 1] = [lines[start], "    @try {"] + body + catch + ["}"]
    wrapped.append(name)

io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print("wrapped:", len(wrapped))
print(", ".join(wrapped))
