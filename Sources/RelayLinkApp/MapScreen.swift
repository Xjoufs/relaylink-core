import MapKit
import RelayLink
import SwiftUI

/// 选点界面：地图上点一下定目标，也可以搜地名。
/// 定位流只在会话进入 streaming 之后才发，所以选点不需要任何权限。
struct ContentView: View {
    @ObservedObject var model: InjectionModel
    @Environment(\.scenePhase) private var scenePhase

    @State private var camera: MapCameraPosition = .region(
        MKCoordinateRegion(
            center: CLLocationCoordinate2D(latitude: 31.230_400, longitude: 121.473_700),
            span: MKCoordinateSpan(latitudeDelta: 0.05, longitudeDelta: 0.05)
        )
    )
    @State private var query = ""
    @State private var results: [PlaceHit] = []
    @State private var showingLog = false

    var body: some View {
        VStack(spacing: 0) {
            mapLayer
            panel
        }
        .ignoresSafeArea(edges: .top)
        // 不再自动挂载：一次实验就是一次 60 秒的定位消费者，必须由人按下才开始。
        // 进后台时系统会自己把常亮关掉，回前台必须补回来，否则一锁屏链路就断。
        .onChange(of: scenePhase) { _, phase in
            model.noteScenePhase(phase)
            if phase == .active {
                model.rearmScreenAwake()
            }
        }
    }

    // MARK: - 地图

    private var mapLayer: some View {
        MapReader { proxy in
            Map(position: $camera) {
                Marker(model.placeName, coordinate: model.target.coordinate)
                    .tint(.red)
            }
            .mapStyle(.standard(elevation: .flat))
            .onTapGesture { point in
                // 点地图 = 选目标点（转换失败就是点在地图外，忽略）
                if let coordinate = proxy.convert(point, from: .local) {
                    model.setTarget(coordinate, label: "\(coordinate.latitude.fixed(5)), \(coordinate.longitude.fixed(5))")
                }
            }
            .overlay(alignment: .top) { searchBar }
        }
    }

    private var searchBar: some View {
        VStack(spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField("搜索地点", text: $query)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.search)
                    .onSubmit { Task { await search() } }
                if !query.isEmpty {
                    Button {
                        query = ""
                        results = []
                    } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                    }
                }
            }
            .padding(10)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10))

            if !results.isEmpty {
                VStack(spacing: 0) {
                    ForEach(results) { hit in
                        Button {
                            apply(hit)
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(hit.name).font(.subheadline)
                                Text(hit.subtitle).font(.caption2).foregroundStyle(.secondary)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 8)
                            .padding(.horizontal, 10)
                        }
                        Divider()
                    }
                }
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10))
            }
        }
        .padding(10)
    }

    // MARK: - 底部面板

    private var panel: some View {
        VStack(spacing: 10) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(model.placeName).font(.headline).lineLimit(1)
                    Text(String(format: "%.5f, %.5f", model.target.latitude, model.target.longitude))
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
                Spacer()
                statusBadge
            }

            HStack(spacing: 8) {
                Image(systemName: "key.horizontal").font(.caption).foregroundStyle(.secondary)
                TextField("签名服务器", text: $model.backendHost)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.caption, design: .monospaced))
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                TextField("端口", text: $model.backendPort)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.caption, design: .monospaced))
                    .keyboardType(.numberPad)
                    .frame(width: 64)
            }

            if model.running {
                Text("认证通过后，切到「地图」点一下定位按钮，让系统来向本配件要坐标")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

            HStack(spacing: 10) {
                Button {
                    Task { await model.start() }
                } label: {
                    Label(model.running
                          ? (model.experimentRemaining > 0 ? "实验 \(model.experimentRemaining)s" : "运行中")
                          : "实验 60 秒",
                          systemImage: "location.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(model.running || model.attaching)

                Button {
                    model.stop(userInitiated: true)
                } label: {
                    Label("停止", systemImage: "stop.fill").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                // 挂载期间也要能停：扫参数要几百次框架调用，卡住时只能靠这个按钮。
        .disabled(!model.running && !model.attaching)
            }

            Button {
                showingLog.toggle()
            } label: {
                HStack {
                    Text("日志 \(model.lines.count) 行").font(.caption)
                    Spacer()
                    Image(systemName: showingLog ? "chevron.down" : "chevron.up").font(.caption)
                }
            }
            .buttonStyle(.plain)
            .foregroundStyle(.secondary)

            if showingLog {
                ScrollView {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(Array(model.lines.enumerated()), id: \.offset) { _, line in
                            Text(line)
                                .font(.system(size: 10, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
                .frame(height: 160)
                .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
            }
        }
        .padding(14)
        .background(.regularMaterial)
        .clipShape(RoundedRectangle(cornerRadius: 16))
        .padding(.horizontal, 8)
        .padding(.bottom, 8)
    }

    private var statusBadge: some View {
        HStack(spacing: 5) {
            Circle()
                .fill(model.running ? Color.green : Color.secondary)
                .frame(width: 8, height: 8)
            Text(model.phase.uppercased())
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(Color.secondary.opacity(0.12), in: Capsule())
    }

    // MARK: - 搜索

    private func search() async {
        let request = MKLocalSearch.Request()
        request.naturalLanguageQuery = query
        request.resultTypes = [.pointOfInterest, .address]
        guard let response = try? await MKLocalSearch(request: request).start() else {
            results = []
            return
        }
        results = response.mapItems.prefix(6).map { item in
            PlaceHit(
                name: item.name ?? "未命名",
                subtitle: item.placemark.title ?? "",
                coordinate: item.placemark.coordinate
            )
        }
    }

    private func apply(_ hit: PlaceHit) {
        model.setTarget(hit.coordinate, label: hit.name)
        camera = .region(
            MKCoordinateRegion(
                center: hit.coordinate,
                span: MKCoordinateSpan(latitudeDelta: 0.02, longitudeDelta: 0.02)
            )
        )
        query = ""
        results = []
    }
}

struct PlaceHit: Identifiable {
    let id = UUID()
    let name: String
    let subtitle: String
    let coordinate: CLLocationCoordinate2D
}

extension Double {
    func fixed(_ digits: Int) -> String {
        String(format: "%.\(digits)f", self)
    }
}

extension Position {
    var coordinate: CLLocationCoordinate2D {
        CLLocationCoordinate2D(latitude: latitude, longitude: longitude)
    }
}
