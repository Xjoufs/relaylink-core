#!/usr/bin/env sh
# 在没有 macOS 的机器上，对 Sources/RelayShim 做语法级检查。
#
# 它证明的：ObjC 侧的 typedef、函数指针 cast、消息发送、nullability 区段在
#           -Wall -Wextra -fobjc-arc 下零错误零警告。
# 它不证明的：链接、运行、CoreAccessories 的真实 selector 是否存在——那些只有
#           真机或 CI 的 macOS runner 能验。
#
# 桩头文件在 Tools/shim-stubs/，只覆盖 Foundation 里被用到的几个声明，
# 不是替代 SDK，也不要拿去编译进产物。
set -eu
cd "$(dirname "$0")/.."

IMAGE="${SHIMCHECK_IMAGE:-docker.m.daocloud.io/library/swift:6.0}"

CLANG_ARGS="-fobjc-arc -fblocks -fobjc-runtime=ios-16.0 -Wall -Wextra -fsyntax-only -x objective-c -ITools/shim-stubs -ISources/RelayShim Sources/RelayShim/TransportShim.m"

# 两种跑法：宿主机有 docker 就用容器里的 clang；已经身处有 clang 的环境（比如
# `docker run --entrypoint sh ... Tools/shimcheck.sh`）就直接调。
if command -v docker >/dev/null 2>&1; then
  # shellcheck disable=SC2086
  docker run --rm -v "$(pwd)":/src -w /src "$IMAGE" clang $CLANG_ARGS
else
  # shellcheck disable=SC2086
  clang $CLANG_ARGS
fi

echo "shimcheck: ok"
