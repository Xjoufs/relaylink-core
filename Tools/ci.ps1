# 一键：触发构建 → 等待 → 下载 → 安装 → 拉起。断网时自动重试。
param([switch]$SkipRun, [switch]$InstallOnly)
$ErrorActionPreference = "Continue"
$repo = "Xjoufs/relaylink-cleanroom"
$pdm = "C:\Users\zhou_\AppData\Local\Programs\Python\Python312\Scripts\pymobiledevice3.exe"
function Try-Gh([scriptblock]$block, [int]$times = 8) {
    for ($i = 1; $i -le $times; $i++) {
        $out = & $block 2>&1
        if ($LASTEXITCODE -eq 0) { return $out }
        Start-Sleep -Seconds 15
    }
    throw "GitHub 不可达（重试 $times 次）"
}
if (-not $InstallOnly) {
    if (-not $SkipRun) { Try-Gh { gh workflow run apple.yml --ref main --repo $repo | Out-Null } | Out-Null; Start-Sleep -Seconds 20 }
    $rid = ((Try-Gh { gh run list --repo $repo --limit 1 --json databaseId }) | ConvertFrom-Json)[0].databaseId
    "run=$rid"
    gh run watch $rid --repo $repo --interval 20 | Out-Null
    (Try-Gh { gh run view $rid --repo $repo --json jobs }) | ConvertFrom-Json | ForEach-Object { $_.jobs | ForEach-Object { "  {0,-30} {1}" -f $_.name, $_.conclusion } }
    Remove-Item -Recurse -Force out\dl-ipa -ErrorAction SilentlyContinue
    Try-Gh { gh run download $rid --repo $repo -n RelayLink-adhoc-ipa -D out\dl-ipa } | Out-Null
}
& $pdm apps install out\dl-ipa\RelayLink.ipa 2>&1 | Select-String -Pattern "succeed|ERROR" | Select-Object -Last 1
& $pdm developer dvt launch "com.xjoufs.azazel" 2>&1 | Select-String -Pattern "pid" | Select-Object -Last 1