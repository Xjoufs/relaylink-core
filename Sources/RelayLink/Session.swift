import Foundation

// MARK: - 会话状态机
//
// 表达层选择：状态机是 Sendable 值类型，`handle(_:)` 只返回 Effect，
// 不碰 I/O、不碰时钟、不持有回调。所有副作用由边界层执行。
// 这样每一条迁移都可以用纯断言穷举，不需要跑真实链路。

public struct Session: Sendable, Equatable {

    public enum Phase: String, Sendable, Equatable {
        case dormant        // 没有链路
        case negotiating    // 链路已建，正在走鉴权握手
        case authenticating // 证书/挑战交换中
        case ready          // 认证完成，等宿主来订阅定位
        case streaming      // 正在注入
        case dismantling    // 按阶梯退出中
    }

    /// 撤除阶梯。阶段是数据，编排是查表，顺序不写在调用点。
    public enum DismantleStage: String, Sendable, Equatable, CaseIterable {
        case degradeFix        // 先让定位质量变差
        case retireSentences   // 再停止喂语句
        case resetLink         // 再发 RST 摘除配件
        case awaitNativeFix    // 最后等原生定位真的回来
    }

    public enum Event: Sendable, Equatable {
        case linkOpened
        case identificationAccepted
        case identificationRejected(code: UInt8)
        case authenticationSucceeded
        case authenticationFailed(code: UInt8)
        case hostRequestedLocation
        case hostWithdrewLocation
        case dismantleRequested
        case dismantleStep
        case nativeFixRestored
        case linkLost
    }

    public enum Effect: Sendable, Equatable {
        case beginPositionFeed
        case suspendPositionFeed
        case degradeFixQuality
        case emitVoidSentences
        case resetLink
        case releaseAccessory
        case note(String)
    }

    public private(set) var phase: Phase = .dormant
    public private(set) var stage: DismantleStage?

    public init() {}

    // MARK: 迁移

    public mutating func handle(_ event: Event) -> [Effect] {
        switch (phase, event) {

        // 任何阶段掉链子都回到起点——包括握手中途：否则 negotiating 会永远卡住。
        case (_, .linkLost):
            if phase == .dormant { return [] }
            phase = .dormant
            stage = nil
            return [.note("link lost")]

        case (.dormant, .linkOpened):
            phase = .negotiating
            return [.note("link opened")]

        case (.negotiating, .identificationAccepted):
            phase = .authenticating
            return []

        case (.negotiating, .identificationRejected(let code)):
            phase = .dormant
            return [.note("identification rejected: \(code)"), .resetLink]

        case (.authenticating, .authenticationSucceeded):
            phase = .ready
            return []

        case (.authenticating, .authenticationFailed(let code)):
            phase = .dormant
            return [.note("authentication failed: \(code)"), .resetLink]

        case (.ready, .hostRequestedLocation):
            phase = .streaming
            return [.beginPositionFeed]

        case (.streaming, .hostWithdrewLocation):
            phase = .ready
            return [.suspendPositionFeed]

        // 进入撤除：第一次就地执行阶梯第一级。
        case (_, .dismantleRequested) where phase != .dismantling:
            phase = .dismantling
            stage = .degradeFix
            return effects(for: .degradeFix)

        case (.dismantling, .dismantleStep):
            guard let current = stage,
                  let index = DismantleStage.allCases.firstIndex(of: current),
                  index + 1 < DismantleStage.allCases.count else {
                return []
            }
            let next = DismantleStage.allCases[index + 1]
            stage = next
            return effects(for: next)

        case (.dismantling, .nativeFixRestored):
            phase = .dormant
            stage = nil
            return [.note("native fix restored")]

        case (.dismantling, .hostRequestedLocation):
            // 撤除中不重新开始注入，避免和原生定位打架。
            return [.note("ignored location request during dismantling")]

        default:
            return []
        }
    }

    private func effects(for stage: DismantleStage) -> [Effect] {
        switch stage {
        case .degradeFix:      return [.degradeFixQuality, .emitVoidSentences]
        case .retireSentences: return [.suspendPositionFeed]
        case .resetLink:       return [.resetLink]
        case .awaitNativeFix:  return [.releaseAccessory]
        }
    }

    /// 宿主侧发来的消息号 → 事件。返回 nil 表示这条消息不由本状态机处理。
    public static func event(for message: SessionMessage) -> Event? {
        switch message {
        case .identificationAccepted:    return .identificationAccepted
        case .identificationRejected:    return .identificationRejected(code: 0)
        case .authenticationSucceeded:   return .authenticationSucceeded
        case .authenticationFailed:      return .authenticationFailed(code: 0)
        case .startLocation:             return .hostRequestedLocation
        case .stopLocation:              return .hostWithdrewLocation
        default:                          return nil
        }
    }
}
