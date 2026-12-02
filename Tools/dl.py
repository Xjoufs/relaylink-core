#!/usr/bin/env python3
"""多线程分块下载器 —— 单连接被限速时靠并发拉总带宽。

用法：python Tools/dl.py URL 输出路径 [线程数]
说明：先 HEAD 拿长度与 Accept-Ranges；不支持 Range 就退回单线程。
进度每 2 秒打到 stderr，中断可重跑（已存在且等长的文件直接跳过）。
"""
import os
import sys
import time
import threading
import urllib.request

BLOCK = 1 << 16


def head(url):
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=30) as r:
        return int(r.headers.get("Content-Length", 0)), r.headers.get("Accept-Ranges", "")


def fetch(url, start, end, fp, lock, state, idx):
    """拉 [start, end] 这一段，写进已打开的 fp。"""
    attempt = 0
    while start <= end:
        attempt += 1
        if attempt > 12:
            state["dead"].append(idx)
            return
        span = min(BLOCK * 4, end - start + 1)
        req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{start + span - 1}"})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                data = r.read()
            if not data:
                time.sleep(1.0)
                continue
            with lock:
                fp.seek(start)
                fp.write(data)
                state["done"] += len(data)
            start += len(data)
            attempt = 0
        except Exception:
            time.sleep(0.6 * attempt)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    url, out = sys.argv[1], sys.argv[2]
    nthread = int(sys.argv[3]) if len(sys.argv) > 3 else 8

    size, ranges = head(url)
    if size == 0:
        print("拿不到长度，退回单线程", file=sys.stderr)
        urllib.request.urlretrieve(url, out)
        return 0
    print(f"总大小 {size/1048576:.1f} MB  Accept-Ranges={ranges!r}  线程 {nthread}", file=sys.stderr)

    if os.path.exists(out) and os.path.getsize(out) == size:
        print("文件已完整，跳过", file=sys.stderr)
        return 0

    # 预分配
    with open(out, "wb") as f:
        f.truncate(size)

    if ranges.lower() != "bytes":
        nthread = 1

    per = size // nthread
    spans = [(i * per, size - 1 if i == nthread - 1 else (i + 1) * per - 1) for i in range(nthread)]
    state = {"done": 0, "dead": []}
    lock = threading.Lock()
    fp = open(out, "r+b")

    threads = [
        threading.Thread(target=fetch, args=(url, s, e, fp, lock, state, i), daemon=True)
        for i, (s, e) in enumerate(spans)
    ]
    t0 = time.time()
    for t in threads:
        t.start()

    last = 0
    while any(t.is_alive() for t in threads):
        time.sleep(2)
        got = state["done"]
        rate = (got - last) / 2 / 1024
        last = got
        pct = got / size * 100
        eta = (size - got) / max(rate * 1024, 1) / 60
        print(f"{pct:5.1f}%  {got/1048576:6.1f}/{size/1048576:.1f} MB  {rate:7.1f} KB/s  剩 {eta:5.1f} 分",
              file=sys.stderr, flush=True)

    fp.close()
    ok = os.path.getsize(out) == size and not state["dead"]
    print(f"{'完成' if ok else '不完整'} 用时 {(time.time()-t0)/60:.1f} 分  失败段 {state['dead']}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
