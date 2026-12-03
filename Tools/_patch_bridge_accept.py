import io

p = "Sources/RelayLink/AccessoryBridge.swift"
s = io.open(p, encoding="utf-8").read()

def sub(old, new, why):
    global s
    assert s.count(old) == 1, why
    s = s.replace(old, new, 1)

sub("""                    for publish in [false, true] {
                        let trial = UUID().uuidString""",
    """                    for publish in [false, true] {
                        let trial = UUID().uuidString
                        // 必须在建之前取快照：拿别的键（connectionIdentifier）的快照来比，
                        // 只要历史上留过任何端点，第一个候选就会被判成功。
                        let beforeCreate = RLXEndpointUUIDs(client, handle) as? [String] ?? []""", "before snapshot")

sub("""                        let endpointKey = now.first ?? trial
                        if created != nil || !now.isEmpty {""",
    """                        let endpointKey = now.first ?? trial
                        let added = now.filter { !beforeCreate.contains($0) }
                        onTrace?("  -> 新增端点 \\(added.count) 个")
                        if created != nil || !added.isEmpty {""", "accept criterion")

io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("bridge patched")
