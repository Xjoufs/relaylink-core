import io, re
p = r"project.yml"
s = io.open(p, encoding="utf-8").read()
assert "NSLocationWhenInUseUsageDescription" in s
s = s.replace("""    properties:
      CFBundleDisplayName: RelayLink""", """    properties:
      CFBundleDisplayName: RelayLink
      UIBackgroundModes:
        - audio""", 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("yaml ok")
