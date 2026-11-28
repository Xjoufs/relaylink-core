#!/usr/bin/env python3
"""结构性距离测量：把本目录的源码与"对端仓库"逐文件比对。

它量的不是文字重复，而是**归一化 token 之后的 n-gram 重合度**——
注释、空白、命名风格、字符串内容都被抹掉，剩下的只有结构。

用法：
    python Tools/similarity.py <对端目录> [--shingle 5] [--threshold 0.12]

退出码：0 = 全部低于阈值；1 = 有文件超阈值。
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SOURCE_SUFFIXES = {".swift", ".m", ".mm", ".h"}

BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
LINE_COMMENT = re.compile(r"//[^\n]*")
STRING_LITERAL = re.compile(r'"(?:\\.|[^"\\])*"')
NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def normalise(text: str) -> list[str]:
    """去注释、去字面量、拆驼峰、统一小写。"""
    text = BLOCK_COMMENT.sub(" ", text)
    text = LINE_COMMENT.sub(" ", text)
    text = STRING_LITERAL.sub(' "" ', text)
    text = NUMBER.sub(" 0 ", text)
    tokens: list[str] = []
    for identifier in IDENTIFIER.findall(text):
        tokens.extend(part.lower() for part in CAMEL.findall(identifier))
    return tokens


def shingles(tokens: list[str], size: int) -> set[tuple[str, ...]]:
    if len(tokens) < size:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i : i + size]) for i in range(len(tokens) - size + 1)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass
class SourceFile:
    path: Path
    tokens: list[str]
    grams: set

    @property
    def label(self) -> str:
        return self.path.name


def collect(root: Path, shingle: int) -> list[SourceFile]:
    files: list[SourceFile] = []
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() not in SOURCE_SUFFIXES or not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8", errors="replace")
        tokens = normalise(raw)
        if not tokens:
            continue
        files.append(SourceFile(path=path, tokens=tokens, grams=shingles(tokens, shingle)))
    return files


def longest_common_run(a: list[str], b: list[str]) -> int:
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    block = matcher.find_longest_match(0, len(a), 0, len(b))
    return block.size


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("counterpart", type=Path, help="对端源码根目录")
    parser.add_argument("--shingle", type=int, default=5)
    parser.add_argument("--threshold", type=float, default=0.12)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent / "Sources")
    args = parser.parse_args()

    ours = collect(args.root, args.shingle)
    theirs = collect(args.counterpart, args.shingle)

    if not ours or not theirs:
        print("没有可比较的源文件。", file=sys.stderr)
        return 2

    print(f"本端文件 {len(ours)} 个，对端文件 {len(theirs)} 个，shingle = {args.shingle}\n")
    header = f"{'本端文件':<28}{'最相似的对端文件':<34}{'Jaccard':>9}{'最长公共序列':>14}"
    print(header)
    print("-" * len(header))

    worst = 0.0
    failures: list[str] = []
    for mine in ours:
        scored = sorted(((jaccard(mine.grams, other.grams), other) for other in theirs),
                        key=lambda item: item[0], reverse=True)
        score, closest = scored[0]
        run = longest_common_run(mine.tokens, closest.tokens) if score > 0 else 0
        worst = max(worst, score)
        flag = "" if score < args.threshold else "  <== 超阈值"
        if score >= args.threshold:
            failures.append(mine.label)
        print(f"{mine.label:<28}{closest.label:<34}{score:>9.4f}{run:>14}{flag}")

    mine_vocab = set().union(*(set(f.tokens) for f in ours))
    their_vocab = set().union(*(set(f.tokens) for f in theirs))
    overlap = jaccard(mine_vocab, their_vocab)

    print()
    print(f"最高单文件 Jaccard : {worst:.4f}（阈值 {args.threshold}）")
    print(f"整体词汇表 Jaccard : {overlap:.4f}")
    if failures:
        print(f"未通过：{', '.join(failures)}")
        return 1
    print("全部低于阈值。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
