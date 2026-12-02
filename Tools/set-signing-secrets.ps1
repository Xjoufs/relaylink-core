# 把签名物料写进 GitHub 的 ios-signing 环境。
#   .\Tools\set-signing-secrets.ps1 -Profile <path.mobileprovision> -P12 <path.p12> `
#        -P12Password <p12密码> -BundleId com.xjoufs.relaylink
# 校验不通过就直接退出，不会写半套。
param(
    [Parameter(Mandatory = $true)][string]$Profile,
    [Parameter(Mandatory = $true)][string]$P12,
    [Parameter(Mandatory = $true)][string]$P12Password,
    [string]$BundleId = "com.xjoufs.relaylink",
    [string]$TeamId = "P3VKDRWCK6",
    [string]$Udid = "00008110-000A2D8E0E30A01E",
    [string]$Repo = "Xjoufs/relaylink-cleanroom",
    [string]$Environment = "ios-signing"
)

$ErrorActionPreference = "Stop"
$py = "C:\Users\zhou_\AppData\Local\Programs\Python\Python312\python.exe"

foreach ($f in @($Profile, $P12)) {
    if (-not (Test-Path $f)) { throw "找不到文件: $f" }
}

# 1) 先验证描述文件确实能用：Team / 精确 App ID / 这台手机 / 不是 Development
$check = & $py -c @"
import datetime, plistlib, re, sys
raw = open(sys.argv[1],'rb').read()
m = re.search(rb'<\?xml.*?</plist>', raw, re.S)
if not m: sys.exit('描述文件里找不到 plist')
p = plistlib.loads(m.group(0))
ent = p.get('Entitlements', {})
team, bundle, udid = sys.argv[2], sys.argv[3], sys.argv[4]
now = datetime.datetime.now(datetime.timezone.utc)
prob = []
if ent.get('get-task-allow') is not False: prob.append('不是 Ad Hoc（get-task-allow 为 true）')
if p.get('ProvisionsAllDevices'): prob.append('是 Enterprise 描述文件')
if team not in p.get('TeamIdentifier', []): prob.append('Team 不匹配')
if not any(ent.get('application-identifier') == pre + '.' + bundle for pre in p.get('ApplicationIdentifierPrefix', [])):
    prob.append('App ID 不是 ' + bundle + '（当前 ' + str(ent.get('application-identifier')) + '）')
if udid not in p.get('ProvisionedDevices', []): prob.append('这台手机的 UDID 不在描述文件里')
exp = p.get('ExpirationDate')
if not isinstance(exp, datetime.datetime) or exp <= now.replace(tzinfo=None): prob.append('已过期')
print('NAME=' + str(p.get('Name')))
print('EXP=' + str(exp))
print('DEVS=' + str(len(p.get('ProvisionedDevices') or [])))
print('PROB=' + '; '.join(prob))
"@ $Profile $TeamId $BundleId $Udid

$prob = ($check | Where-Object { $_ -like "PROB=*" }) -replace '^PROB=', ''
if ($prob) { $check | ForEach-Object { Write-Host $_ }; throw "描述文件不合格: $prob" }
$check | ForEach-Object { Write-Host $_ }

# 2) 写变量
gh variable set IOS_BUNDLE_ID --repo $Repo --env $Environment --body $BundleId
gh variable set APPLE_TEAM_ID  --repo $Repo --env $Environment --body $TeamId

# 3) 写密钥（base64 走 stdin，避免命令行长度限制）
function Set-SecretFromFile([string]$name, [string]$path) {
    $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($path))
    $b64 | gh secret set $name --repo $Repo --env $Environment
    if ($LASTEXITCODE -ne 0) { throw "写 secret 失败: $name" }
    Write-Host "已写入 $name（$([math]::Round((Get-Item $path).Length/1KB,1)) KB）"
}
Set-SecretFromFile "IOS_ADHOC_PROFILE_BASE64" $Profile
Set-SecretFromFile "IOS_DISTRIBUTION_P12_BASE64" $P12
$P12Password | gh secret set IOS_DISTRIBUTION_P12_PASSWORD --repo $Repo --env $Environment
$Udid | gh secret set IOS_DEVICE_UDID --repo $Repo --env $Environment

Write-Host ""
Write-Host "完成。触发方式:"
Write-Host "  gh workflow run apple.yml --ref main --repo $Repo"
Write-Host "产物: RelayLink-adhoc-ipa"
