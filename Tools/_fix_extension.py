import io

p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

# 1) 把误插到 @main 前面的扩展整段摘掉
ext_start = s.find("extension InjectionModel: CLLocationManagerDelegate {")
assert ext_start != -1
ext_end = s.find("struct RelayLinkApp: App {", ext_start)
assert ext_end != -1
ext_block = s[ext_start:ext_end]
s = s[:ext_start] + s[ext_end:]

# 2) 类要继承 NSObject，才可能实现 CLLocationManagerDelegate（NSObjectProtocol）
old = "final class InjectionModel: ObservableObject {"
new = "final class InjectionModel: NSObject, ObservableObject {"
assert s.count(old) == 1, "类声明没匹配"
s = s.replace(old, new)

# 3) 扩展挪到文件末尾
s = s.rstrip() + "\n\n" + ext_block.rstrip() + "\n"

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
