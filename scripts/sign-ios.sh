#!/usr/bin/env bash
# 在 GitHub 托管的 macOS runner 上产出一份登记了指定 UDID 的 Ad Hoc IPA。
# 只在临时 keychain / 临时目录里处理签名物料，退出时全部清掉，任何密钥都不打印。
set -euo pipefail

fail() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }
say()  { printf '%s\n' "$1"; }

for key in IOS_BUNDLE_ID APPLE_TEAM_ID IOS_DISTRIBUTION_P12_BASE64 \
           IOS_DISTRIBUTION_P12_PASSWORD IOS_ADHOC_PROFILE_BASE64 IOS_DEVICE_UDID RUNNER_TEMP; do
  [[ -n "${!key:-}" ]] || fail "缺少签名参数: $key"
done
for tool in xcodebuild security codesign openssl python3; do
  command -v "$tool" >/dev/null || fail "缺少工具: $tool"
done

TMP="$(mktemp -d "$RUNNER_TEMP/sign.XXXXXXXX")"
KEYCHAIN="$TMP/signing.keychain-db"
KEYCHAIN_PASS="$(openssl rand -hex 24)"
PROFILE_DIR="$HOME/Library/MobileDevice/Provisioning Profiles"
ORIGINAL_KEYCHAINS="$(security list-keychains -d user | tr -d '"')"

cleanup() {
  local status=$?
  security list-keychains -d user -s $ORIGINAL_KEYCHAINS >/dev/null 2>&1 || true
  security delete-keychain "$KEYCHAIN" >/dev/null 2>&1 || true
  rm -rf "$TMP"
  exit "$status"
}
trap cleanup EXIT

# ---------- 1. 物料落地 ----------
python3 - "$TMP" <<'PY'
import base64, binascii, os, pathlib, re, sys
tmp = pathlib.Path(sys.argv[1])
team, bundle, udid = os.environ["APPLE_TEAM_ID"], os.environ["IOS_BUNDLE_ID"], os.environ["IOS_DEVICE_UDID"]
if not re.fullmatch(r"[A-Z0-9]{10}", team): raise SystemExit("ERROR: APPLE_TEAM_ID 格式不对")
if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", bundle): raise SystemExit("ERROR: IOS_BUNDLE_ID 格式不对")
if not re.fullmatch(r"[A-Fa-f0-9-]{20,40}", udid): raise SystemExit("ERROR: IOS_DEVICE_UDID 格式不对")
for env, name in (("IOS_DISTRIBUTION_P12_BASE64", "cert.p12"),
                  ("IOS_ADHOC_PROFILE_BASE64", "profile.mobileprovision")):
    try:
        data = base64.b64decode("".join(os.environ[env].split()), validate=True)
    except (ValueError, binascii.Error):
        raise SystemExit("ERROR: " + env + " 不是合法 base64")
    if not data: raise SystemExit("ERROR: " + env + " 是空的")
    (tmp / name).write_bytes(data)
PY

# ---------- 2. 描述文件校验 ----------
security cms -D -i "$TMP/profile.mobileprovision" > "$TMP/profile.plist" 2>/dev/null \
  || fail "描述文件解不开"
PROFILE_UUID="$(python3 - "$TMP/profile.plist" <<'PY'
import datetime, os, pathlib, plistlib, sys
p = plistlib.loads(pathlib.Path(sys.argv[1]).read_bytes())
team, bundle = os.environ["APPLE_TEAM_ID"], os.environ["IOS_BUNDLE_ID"]
ent = p.get("Entitlements", {})
now = datetime.datetime.now(datetime.timezone.utc)
exp, cre = p.get("ExpirationDate"), p.get("CreationDate")
if not isinstance(exp, datetime.datetime) or exp.replace(tzinfo=datetime.timezone.utc) <= now:
    raise SystemExit("ERROR: 描述文件已过期")
if not isinstance(cre, datetime.datetime) or cre.replace(tzinfo=datetime.timezone.utc) > now:
    raise SystemExit("ERROR: 描述文件还没生效")
if team not in p.get("TeamIdentifier", []) or ent.get("com.apple.developer.team-identifier") != team:
    raise SystemExit("ERROR: 描述文件的 Team 与 APPLE_TEAM_ID 不一致")
if not any(ent.get("application-identifier") == pre + "." + bundle
           for pre in p.get("ApplicationIdentifierPrefix", [])):
    raise SystemExit("ERROR: 描述文件的 App ID 与本项目 bundle id 不一致（不接受通配符）")
if "iOS" not in p.get("Platform", []):
    raise SystemExit("ERROR: 不是 iOS 的描述文件")
if ent.get("get-task-allow") is not False or p.get("ProvisionsAllDevices", False):
    raise SystemExit("ERROR: 需要 Ad Hoc 分发描述文件，不能用 Development / Enterprise")
if os.environ["IOS_DEVICE_UDID"] not in p.get("ProvisionedDevices", []):
    raise SystemExit("ERROR: 这台手机不在描述文件的 ProvisionedDevices 里")
print(p["UUID"])
PY
)" || fail "描述文件校验失败"
say "描述文件 OK: $PROFILE_UUID"

# ---------- 3. 导入证书并挑出匹配的分发身份 ----------
security create-keychain -p "$KEYCHAIN_PASS" "$KEYCHAIN"
security set-keychain-settings -lut 3600 "$KEYCHAIN"
security unlock-keychain -p "$KEYCHAIN_PASS" "$KEYCHAIN"
if ! security import "$TMP/cert.p12" -k "$KEYCHAIN" -P "$IOS_DISTRIBUTION_P12_PASSWORD" \
       -T /usr/bin/codesign -T /usr/bin/security >/dev/null 2>&1; then
  # OpenSSL 3 导出的 p12 用 PBES2，macOS 的 security 不认，得先重封成老算法。
  # 私钥只走管道，不落明文文件。
  OPENSSL3=""
  for candidate in /opt/homebrew/opt/openssl@3/bin/openssl /usr/local/opt/openssl@3/bin/openssl \
                   /opt/homebrew/bin/openssl "$(command -v openssl || true)"; do
    [ -n "$candidate" ] && [ -x "$candidate" ] || continue
    if "$candidate" version 2>/dev/null | grep -q '^OpenSSL 3'; then OPENSSL3="$candidate"; break; fi
  done
  [ -n "$OPENSSL3" ] || fail "找不到 OpenSSL 3；macOS 自带的 LibreSSL 转不了这种 p12"
  say "导入失败，改用 $OPENSSL3 重封 p12"

  "$OPENSSL3" pkcs12 -in "$TMP/cert.p12" -nodes -passin env:IOS_DISTRIBUTION_P12_PASSWORD \
      -out "$TMP/chain.pem" 2>"$TMP/decode.err" || { cat "$TMP/decode.err"; fail "p12 打不开：密码错或文件损坏"; }

  # 先试 -legacy（一条命令搞定），不行再用显式老参数
  if ! "$OPENSSL3" pkcs12 -export -legacy -in "$TMP/chain.pem" \
        -passout env:IOS_DISTRIBUTION_P12_PASSWORD -out "$TMP/compat.p12" 2>"$TMP/export.err"; then
    if ! "$OPENSSL3" pkcs12 -export -in "$TMP/chain.pem" \
          -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES -macalg sha1 \
          -passout env:IOS_DISTRIBUTION_P12_PASSWORD -out "$TMP/compat.p12" 2>>"$TMP/export.err"; then
      cat "$TMP/export.err"
      fail "p12 重封失败"
    fi
  fi
  rm -f "$TMP/chain.pem"

  security import "$TMP/compat.p12" -k "$KEYCHAIN" -P "$IOS_DISTRIBUTION_P12_PASSWORD" \
      -T /usr/bin/codesign -T /usr/bin/security >/dev/null 2>&1 || fail "重封后的 p12 仍导入失败"
  say "p12 已按兼容格式重新封装后导入"
fi
security set-key-partition-list -S apple-tool:,apple:,codesign: -k "$KEYCHAIN_PASS" "$KEYCHAIN" >/dev/null 2>&1
security list-keychains -d user -s "$KEYCHAIN" $ORIGINAL_KEYCHAINS

IDENTITY="$(python3 - "$TMP" <<'PY'
import hashlib, pathlib, plistlib, re, subprocess, sys
tmp = pathlib.Path(sys.argv[1])
p = plistlib.loads((tmp / "profile.plist").read_bytes())
certs = {hashlib.sha1(c).hexdigest().upper() for c in p.get("DeveloperCertificates", []) if isinstance(c, bytes)}
out = subprocess.run(["security", "find-identity", "-v", "-p", "codesigning"],
                     capture_output=True, text=True).stdout
ids = re.findall(r'\)\s+([0-9A-Fa-f]{40})\s+"((?:Apple Distribution|iPhone Distribution):[^"]+)"', out)
matches = [d.upper() for d, _ in ids if d.upper() in certs]
if len(matches) != 1:
    raise SystemExit("ERROR: 与描述文件匹配的分发身份有 %d 个，需要恰好 1 个" % len(matches))
print(matches[0])
PY
)" || fail "找不到匹配的签名身份"
say "签名身份 OK: $IDENTITY"

# ---------- 4. 安装描述文件 ----------
mkdir -p "$PROFILE_DIR"
cp "$TMP/profile.mobileprovision" "$PROFILE_DIR/$PROFILE_UUID.mobileprovision"

# ---------- 5. 归档 ----------
# 归档阶段按描述文件手动签名；IPA 由本脚本自己打包（不走 exportArchive）。
METHOD=ad-hoc

# 描述文件只能挂在 App 这个 target 上：框架 target 一旦拿到 PROVISIONING_PROFILE_SPECIFIER
# 就会报 "does not support provisioning profiles"，所以走 per-target 的 xcconfig。
cat > Config/Signing.xcconfig <<EOF
// 由 scripts/sign-ios.sh 在构建前覆写，不要手改。
// 只给 App target：框架 target 一旦拿到 profile / Manual / 同一个 bundle id 就会出事——
// 前两者让 exportArchive 报 "does not support provisioning profiles"，
// 后者让安装报 DuplicateIdentifier（父 bundle 与 RelayLink.framework 同名）。
CODE_SIGN_STYLE = Manual
PROVISIONING_PROFILE_SPECIFIER = $PROFILE_UUID
PRODUCT_BUNDLE_IDENTIFIER = $IOS_BUNDLE_ID
EOF
say "已写 Config/Signing.xcconfig（profile $PROFILE_UUID / bundle $IOS_BUNDLE_ID 只挂在 App target）"

set -x
xcodebuild -project RelayLink.xcodeproj -scheme RelayLinkApp -configuration Release \
  -destination 'generic/platform=iOS' -archivePath "$TMP/RelayLink.xcarchive" \
  -derivedDataPath "$TMP/DerivedData" \
  DEVELOPMENT_TEAM="$APPLE_TEAM_ID" CODE_SIGN_IDENTITY="$IDENTITY" \
  OTHER_CODE_SIGN_FLAGS="--keychain $KEYCHAIN" archive
set +x

# ---------- 6. 打包 ----------
# 不用 xcodebuild -exportArchive：它在导出阶段会把内嵌框架也当成需要描述文件的 target，
# 报 "RelayLink.framework does not support provisioning profiles"。归档产物里 App 已经
# 按指定描述文件签好，这里直接按 IPA 结构打包，效果与 Ad Hoc 导出等价，且结果可逐项自检。
APP_IN_ARCHIVE="$TMP/RelayLink.xcarchive/Products/Applications/RelayLinkApp.app"
[[ -d "$APP_IN_ARCHIVE" ]] || fail "归档里没有 RelayLinkApp.app"

rm -rf "$TMP/Payload" "$TMP/stage"
mkdir -p "$TMP/Payload" "$TMP/stage"
cp -R "$APP_IN_ARCHIVE" "$TMP/Payload/"
IPA="$TMP/RelayLink.ipa"
( cd "$TMP" && /usr/bin/zip -qry "$IPA" Payload )
unzip -q "$IPA" -d "$TMP/extracted"

# ---------- 7. 自检 ----------
APP="$(find "$TMP/extracted/Payload" -maxdepth 1 -name '*.app' | head -n1)"
[[ -n "$APP" ]] || fail "IPA 里没有 .app"
codesign --verify --deep --strict "$APP" || fail "签名校验失败"
cmp -s "$APP/embedded.mobileprovision" "$TMP/profile.mobileprovision" || fail "内嵌描述文件与预期不一致"
python3 - "$APP" "$IDENTITY" <<'PY'
import os, pathlib, plistlib, subprocess, sys
app = pathlib.Path(sys.argv[1])
info = plistlib.loads((app / "Info.plist").read_bytes())
if info.get("CFBundleIdentifier") != os.environ["IOS_BUNDLE_ID"]:
    raise SystemExit("ERROR: bundle id 与 IOS_BUNDLE_ID 不一致")
raw = subprocess.run(["codesign", "-d", "--entitlements", ":-", str(app)],
                     capture_output=True).stdout
ent = plistlib.loads(raw)
if ent.get("get-task-allow", False):
    raise SystemExit("ERROR: 产物带 get-task-allow，成了开发签名")
want = os.environ["APPLE_TEAM_ID"] + "." + os.environ["IOS_BUNDLE_ID"]
if ent.get("application-identifier") != want:
    raise SystemExit("ERROR: application-identifier=%r 期望 %r"
                     % (ent.get("application-identifier"), want))
# 主线代码必须由同一张分发证书签，不能是临时签名。
# 注意：中间 CA 那行是 "Authority=Apple Worldwide Developer Relations ..."，**没有冒号**，
# 所以不能按 ':' 切分（会 IndexError）。
out = subprocess.run(["codesign", "-dvv", str(app)], capture_output=True, text=True).stderr
auth = [l[len("Authority="):].strip() for l in out.splitlines() if l.startswith("Authority=")]
print("签名链: " + " <- ".join(auth))
if not auth or not auth[0].startswith("Apple Distribution"):
    raise SystemExit("ERROR: 签名主体不是 Apple Distribution: %r" % auth)
print("产物自检 OK: " + info["CFBundleIdentifier"] + " " + info.get("CFBundleShortVersionString", "?"))
PY

mkdir -p artifacts
cp "$IPA" artifacts/RelayLink.ipa
{
  say "PASS: Ad Hoc IPA 已导出并通过本地校验"
  say "method=$METHOD  team=$APPLE_TEAM_ID  bundle=$IOS_BUNDLE_ID"
  say "profile=$PROFILE_UUID  identity=$IDENTITY  udid=$IOS_DEVICE_UDID"
  shasum -a 256 artifacts/RelayLink.ipa
} | tee artifacts/signing-summary.txt
