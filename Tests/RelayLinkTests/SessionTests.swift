import XCTest
@testable import RelayLink

final class SessionTests: XCTestCase {

    private func drive(_ events: [Session.Event]) -> (Session, [Session.Effect]) {
        var session = Session()
        var collected: [Session.Effect] = []
        for event in events {
            collected.append(contentsOf: session.handle(event))
        }
        return (session, collected)
    }

    func testHappyPathReachesStreaming() {
        let (session, effects) = drive([
            .linkOpened,
            .identificationAccepted,
            .authenticationSucceeded,
            .hostRequestedLocation
        ])
        XCTAssertEqual(session.phase, .streaming)
        XCTAssertEqual(effects, [.note("link opened"), .beginPositionFeed])
    }

    func testRejectedIdentificationResetsLink() {
        let (session, effects) = drive([.linkOpened, .identificationRejected(code: 3)])
        XCTAssertEqual(session.phase, .dormant)
        XCTAssertTrue(effects.contains(.resetLink))
    }

    /// 撤除阶梯必须严格按序，且每一级只出自己那一组效果。
    func testDismantleLadderOrder() {
        var session = Session()
        _ = session.handle(.linkOpened)
        _ = session.handle(.identificationAccepted)
        _ = session.handle(.authenticationSucceeded)
        _ = session.handle(.hostRequestedLocation)

        var effects = session.handle(.dismantleRequested)
        XCTAssertEqual(session.stage, .degradeFix)
        XCTAssertEqual(effects, [.degradeFixQuality, .emitVoidSentences])

        effects = session.handle(.dismantleStep)
        XCTAssertEqual(session.stage, .retireSentences)
        XCTAssertEqual(effects, [.suspendPositionFeed])

        effects = session.handle(.dismantleStep)
        XCTAssertEqual(session.stage, .resetLink)
        XCTAssertEqual(effects, [.resetLink])

        effects = session.handle(.dismantleStep)
        XCTAssertEqual(session.stage, .awaitNativeFix)
        XCTAssertEqual(effects, [.releaseAccessory])

        // 阶梯到底之后再推不动。
        XCTAssertEqual(session.handle(.dismantleStep), [])

        _ = session.handle(.nativeFixRestored)
        XCTAssertEqual(session.phase, .dormant)
        XCTAssertNil(session.stage)
    }

    /// 撤除中不接受新的定位订阅，避免和原生定位互相覆盖。
    func testLocationRequestIgnoredWhileDismantling() {
        var session = Session()
        _ = session.handle(.linkOpened)
        _ = session.handle(.identificationAccepted)
        _ = session.handle(.authenticationSucceeded)
        _ = session.handle(.dismantleRequested)

        let effects = session.handle(.hostRequestedLocation)
        XCTAssertEqual(effects.count, 1)
        if case .note = effects[0] {} else { XCTFail("应当只是记一条日志") }
        XCTAssertEqual(session.phase, .dismantling)
    }

    func testLinkLostResetsEverything() {
        let (session, _) = drive([.linkOpened, .identificationAccepted, .authenticationSucceeded, .linkLost])
        XCTAssertEqual(session.phase, .dormant)
    }

    /// 每个阶段 × 每个事件都必须有确定结果，不允许崩。
    func testEveryPhaseHandlesEveryEvent() {
        let phases: [Session.Phase] = [.dormant, .negotiating, .authenticating, .ready, .streaming, .dismantling]
        let events: [Session.Event] = [
            .linkOpened, .identificationAccepted, .identificationRejected(code: 1),
            .authenticationSucceeded, .authenticationFailed(code: 2),
            .hostRequestedLocation, .hostWithdrewLocation, .dismantleRequested,
            .dismantleStep, .nativeFixRestored, .linkLost
        ]
        for phase in phases {
            for event in events {
                var session = Session()
                // 走一条达到目标阶段的路径，再喂事件。
                switch phase {
                case .dormant: break
                case .negotiating: _ = session.handle(.linkOpened)
                case .authenticating:
                    _ = session.handle(.linkOpened); _ = session.handle(.identificationAccepted)
                case .ready:
                    _ = session.handle(.linkOpened); _ = session.handle(.identificationAccepted)
                    _ = session.handle(.authenticationSucceeded)
                case .streaming:
                    _ = session.handle(.linkOpened); _ = session.handle(.identificationAccepted)
                    _ = session.handle(.authenticationSucceeded); _ = session.handle(.hostRequestedLocation)
                case .dismantling:
                    _ = session.handle(.linkOpened); _ = session.handle(.identificationAccepted)
                    _ = session.handle(.authenticationSucceeded); _ = session.handle(.dismantleRequested)
                }
                XCTAssertEqual(session.phase, phase, "路径应到达 \(phase)")
                _ = session.handle(event)
                XCTAssertTrue(Session.Phase.allCasesLoose.contains(session.phase))
            }
        }
    }
}

private extension Session.Phase {
    static var allCasesLoose: Set<Session.Phase> { [.dormant, .negotiating, .authenticating, .ready, .streaming, .dismantling] }
}
