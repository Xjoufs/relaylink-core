# -*- coding: utf-8 -*-
"""清掉大小写重复的代理环境变量后再跑 swiftc -parse。"""
import os, subprocess, sys

def clean(env):
    seen = {}
    out = {}
    for k, v in env.items():
        key = k.upper()
        if key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "all_proxy"):
            if key in seen:
                continue
            seen[key] = True
        out[k] = v
    return out

files = sys.argv[1:] or [r"Sources\RelayLinkApp\RelayLinkApp.swift"]
env = clean(os.environ)
r = subprocess.run(["swiftc", "-parse"] + files, cwd=r"E:\WLOC\cleanroom",
                   env=env, capture_output=True, text=True, errors="replace")
print("exit", r.returncode)
print((r.stderr or r.stdout)[:2000])
