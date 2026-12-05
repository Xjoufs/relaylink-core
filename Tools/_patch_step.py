import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
old = """    static func step(from a: Position, to b: Position, meters: Double) -> Position {
        let total = meters(from: a, to: b)
        guard total > 1 else { return b }
        let ratio = meters / total"""
new = """    static func step(from a: Position, to b: Position, distance: Double) -> Position {
        let total = Self.meters(from: a, to: b)
        guard total > 1 else { return b }
        let ratio = distance / total"""
assert old in s
s = s.replace(old, new, 1)
s = s.replace("Self.step(from: currentDrift, to: target, meters: driftStepMeters)",
              "Self.step(from: currentDrift, to: target, distance: driftStepMeters)", 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
