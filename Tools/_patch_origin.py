import io
p = r"Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()
anchor = """    @Published var placeName: String = "上海（默认）"
"""
assert anchor in s
s = s.replace(anchor, anchor + """
    /// 起点默认读偏好（originLat/originLon）；没配过就直接从目标点开始，不做漂移。
    override init() {
        super.init()
        let defaults = UserDefaults.standard
        let lat = defaults.double(forKey: "originLat")
        let lon = defaults.double(forKey: "originLon")
        if lat != 0 || lon != 0 {
            origin = Position(latitude: lat, longitude: lon, altitude: 0)
        }
    }
""", 1)
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("ok")
