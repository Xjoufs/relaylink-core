import io
p="Sources/RelayLink/IAP2Link.swift"
lines=io.open(p,encoding="utf-8").read().split("\n")
out=[l for l in lines if "synAckConsumedSequence" not in l]
io.open(p,"w",encoding="utf-8",newline="\n").write("\n".join(out))
print("removed", len(lines)-len(out))
