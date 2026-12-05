import io
p = r"project.yml"
lines = io.open(p, encoding="utf-8").read().split("\n")
for i, line in enumerate(lines):
    if line.strip() == "CFBundleDisplayName: RelayLink":
        indent = len(line) - len(line.lstrip())
        lines[i+1:i+1] = [" " * indent + "UIBackgroundModes:", " " * (indent + 2) + "- audio"]
        break
else:
    raise SystemExit("anchor not found")
io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print("ok")
