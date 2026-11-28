import XCTest
@testable import RelayLink

/// 任务 2 的产出：`Channel` 的 actor 重入与序号分配。
///
/// 结论分两条：
///
/// 1. **窗口 = 1 时，`submit` 写不出乱序帧。** `ledger.record` 与 `wiring.write` 之间虽然
///    有 await，但窗口只放行一个在途帧，第二个 `submit` 在 `record` 就被拒，压根走不到写。
///    乱序只有在 `receiveWindow > 1` 时才成立——那天必须给写出口加一个 FIFO 队列，
///    不能靠窗口兜底。本文件用 `testWindowOneRejectsSecondInFlight` 把这个前提钉住，
///    谁改大窗口，这条测试会提醒他去看 `submit`。
///
/// 2. **`send` 会漏掉序号。** 原实现先 `nextSequence &+ 1` 再判断能否入队；被窗口拒绝时
///    序号已经消耗，线上于是出现空洞，接收端永远等不回来。`testRejectedSendDoesNotConsumeSequence`
///    就是这个 bug 的复现。
final class ChannelFlowTests: XCTestCase {

    private func makeChannel() -> Channel {
        Channel(profile: .capturePending, wiring: .init { _ in })
    }

    func testWindowOneRejectsSecondInFlight() async {
        let channel = makeChannel()

        let first = await channel.send(control: [.syn], payload: [0x01])
        XCTAssertEqual(first, 0)

        let second = await channel.send(control: [.syn], payload: [0x02])
        XCTAssertNil(second, "窗口只有 1，在途帧未确认前第二帧必须被拒")
        let inFlight = await channel.inFlight
        XCTAssertEqual(inFlight, 1)
    }

    func testRejectedSendDoesNotConsumeSequence() async {
        let channel = makeChannel()

        let first = await channel.send(control: [.syn], payload: [0x01])
        XCTAssertEqual(first, 0)

        // 被拒的这一帧不应该留下痕迹。
        let rejected = await channel.send(control: [.syn], payload: [0x02])
        XCTAssertNil(rejected)

        // 确认掉 0 之后，下一帧必须是 1；拿到 2 就说明中间的空洞已经产生。
        _ = await channel.noteAcknowledgement(0)
        let second = await channel.send(control: [.syn], payload: [0x03])
        XCTAssertEqual(second, 1, "被窗口拒绝的帧不该消耗序号")
    }

    /// 恢复语义：确认之后能继续发，且序号严格递增。
    func testSequenceAdvancesOnlyOnAcceptedFrames() async {
        let channel = makeChannel()

        for expected in UInt8(0)...4 {
            let sequence = await channel.send(control: [.syn], payload: [expected])
            XCTAssertEqual(sequence, expected)
            _ = await channel.noteAcknowledgement(expected)
        }
    }
}
