import io, re

p = "Sources/RelayShim/TransportShim.m"
s = io.open(p, encoding="utf-8").read()

targets = ["RLXCreateEndpointPublishing", "RLXCreateEndpointNamedThree",
           "RLXCreateEndpointNamed", "RLXCreateEndpoint", "RLXCreateConnection",
           "RLXInstanceMethodNames"]

def find_def(name):
    # 定义行的特征：行首是返回类型，紧接着 name(
    m = re.search(r"(?m)^([A-Za-z_][A-Za-z0-9_ <>,*]*?\s*" + name + r"\s*\()", s)
    return m

for name in targets:
    m = find_def(name)
    if not m:
        print("!! 找不到", name)
        continue
    # 跳过已有 @try 的
    seg = s[m.end():m.end() + 200]
    if "@try" in s[m.start():m.start() + 600]:
        print("skip", name)
        continue
    brace = s.index("{", m.end())
    # 从 brace 开始配平
    depth = 0
    j = brace
    while j < len(s):
        c = s[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    end = j
    head = s[:brace + 1]
    body = s[brace + 1:end]
    ret_type = s[m.start():m.start() + 60].split(name)[0].strip()
    default = "NO" if "BOOL" in ret_type else ("None" if ret_type.startswith("void") else "nil")
    catch = '\n    } @catch (NSException *exception) {\n        NSLog(@"[RelayShim] ' + name + ' 抛了 %@: %@", exception.name, exception.reason);\n'
    if default != "None":
        catch += "        return " + default + ";\n"
    catch += "    }\n"
    s = head + "\n    @try {" + body + catch + s[end:]

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("pass2 done")
