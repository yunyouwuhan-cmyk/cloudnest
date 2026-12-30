# 云巢智协 CloudNest 升级脚本（v2.5+）
# 用法：在解压出来的新版目录里运行：
#   powershell -NoProfile -ExecutionPolicy Bypass -File 升级.ps1 -Dest "D:\资料\05_工具\程序\云巢智协"
# 作用：把新版的程序文件覆盖到安装目录（保留 profile/、out/、docs/），再装依赖、验版本、跑自测。
param(
    [string]$Dest = "",
    [switch]$NoTest
)
$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Dest) {
    if (Test-Path (Join-Path $src "profile")) { $Dest = $src }
    elseif (Test-Path "D:\资料\05_工具\程序\云巢智协\cloudnest.py") { $Dest = "D:\资料\05_工具\程序\云巢智协" }
    elseif (Test-Path (Join-Path $env:USERPROFILE "云巢智协\cloudnest.py")) { $Dest = Join-Path $env:USERPROFILE "云巢智协" }
    else { Write-Host "没找到旧版安装目录，请用 -Dest 指定（例如 -Dest D:\CloudNest）。"; exit 2 }
}
if (-not (Test-Path $Dest)) { New-Item -ItemType Directory -Force -Path $Dest | Out-Null }
$destFull = (Resolve-Path $Dest).Path
$srcFull = (Resolve-Path $src).Path
Write-Host "把新版程序文件复制到：$destFull"
if ($destFull.TrimEnd('\') -ieq $srcFull.TrimEnd('\')) {
    Write-Host "（源目录就是安装目录，跳过复制）"
} else {
    $null = robocopy $srcFull $destFull /E /XD profile out docs __pycache__ .git /XF "*.log" ".run.lock" ".tmp*" /R:1 /W:1 /NFL /NDL /NP /NJH /NJS
    if ($LASTEXITCODE -ge 8) { Write-Host "复制程序文件失败（robocopy 退出码 $LASTEXITCODE）。请先关掉工作台黑窗后重试。"; exit 1 }
}
Set-Location $destFull
Write-Host "[1/3] 安装依赖..."
python -m pip install -r requirements.txt --quiet --disable-pip-version-check
Write-Host "[2/3] 版本："
python cloudnest.py version
if (-not $NoTest) {
    Write-Host "[3/3] 自测（约 6 秒）："
    python -m unittest discover -s tests
    if ($LASTEXITCODE -ne 0) { Write-Host "自测未通过，升级可能有问题；请把上面的输出发给维护者。"; exit 1 }
}
Write-Host "升级完成：$destFull（profile/ 与 out/ 未改动）。请重新双击「云巢智协」快捷方式打开工作台。"
