# -*- coding: utf-8 -*-
"""修正重挂代际比较：stop() 会自增代际，必须以 stop 之后的代际为基准。"""
import io

p = r"E:\WLOC\cleanroom\Sources\RelayLinkApp\RelayLinkApp.swift"
s = io.open(p, encoding="utf-8").read()

old = '''        reattachScheduled = true
        let myGeneration = generation
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            self.note("重新挂载：先摘除再挂上")
            self.stop(userInitiated: false)
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            // 代际变了说明用户在这 1.2 秒里点过停止（或又发生了别的重挂），这一轮作废。
            guard !Task.isCancelled, self.generation == myGeneration, !self.running else { return }
            await self.start()
        }
'''
new = '''        reattachScheduled = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reattachScheduled = false }
            self.note("重新挂载：先摘除再挂上")
            self.stop(userInitiated: false)
            // stop() 自己会把代际加一，所以基准要取 stop 之后的值。
            let expected = self.generation
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            // 代际又变了 = 用户在这 1.2 秒里点过停止（或又排了别的重挂），这一轮作废。
            guard !Task.isCancelled, self.generation == expected, !self.running else { return }
            await self.start()
        }
'''
assert old in s
io.open(p, "w", encoding="utf-8", newline="\n").write(s.replace(old, new, 1))
print("ok")
