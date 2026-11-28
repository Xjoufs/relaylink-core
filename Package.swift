// swift-tools-version: 5.9
//
// 这是给"能在非 Apple 平台上编译并端到端跑一遍"准备的 SPM 清单。
// Xcode/iOS 产物仍由 project.yml（XcodeGen）生成，两者共用 Sources/RelayLink 同一份源码。
// 平台相关的部分（Security / CoreAccessories）由 canImport 条件挡在外面，见 Identity.swift、AccessoryBridge.swift。

import PackageDescription

let package = Package(
    name: "RelayLink",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [
        .library(name: "RelayLink", targets: ["RelayLink"]),
        .executable(name: "relaylink-sim", targets: ["RelayLinkSim"])
    ],
    targets: [
        .target(
            name: "RelayLink",
            path: "Sources/RelayLink"
        ),
        .executableTarget(
            name: "RelayLinkSim",
            dependencies: ["RelayLink"],
            path: "Sources/RelayLinkSim"
        ),
        .testTarget(
            name: "RelayLinkTests",
            dependencies: ["RelayLink"],
            path: "Tests/RelayLinkTests"
        )
    ]
)
