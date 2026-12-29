param([string]$DistPath = (Split-Path -Parent $PSScriptRoot), [switch]$Portable)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

python -X utf8 -m unittest discover -v -p "test_*.py"
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
$claudeReceiver = Join-Path $root 'claude_status.ps1'
$appIcon = Join-Path $root 'assets\circlow-fox-tray-mascot.ico'
# The build's date and commit, shown in the settings sidebar and diagnostics.
New-Item -ItemType Directory -Force (Join-Path $root 'work') | Out-Null
$buildInfo = Join-Path $root 'work\build_info.json'
$commit = 'local'
if ((Test-Path -LiteralPath (Join-Path $root '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
    $revision = git -C $root describe --always --abbrev=7 --dirty=+local --match= 2>$null
    if ($revision) { $commit = $revision }
}
@{ commit = $commit; date = (Get-Date -Format 'yyyy-MM-dd HH:mm') } | ConvertTo-Json -Compress | Set-Content -Encoding UTF8 $buildInfo
# A CI runner's checkout path must not become the extraction directory on another PC.
$runtimeArgs = @()
if (-not $Portable) {
    $runtimeArgs = @('--runtime-tmpdir', (Join-Path (Split-Path -Parent $PSScriptRoot) 'runtime-temp'))
}
python -X utf8 -m PyInstaller --noconfirm --onefile --windowed `
  --collect-binaries winpty --collect-data winpty --collect-data tzdata `
  --add-data "$claudeReceiver;." --add-data "$buildInfo;." --add-data "$appIcon;." --icon $appIcon `
  @runtimeArgs --name Circlow `
  --distpath $DistPath `
  --workpath work/pyinstaller `
  --specpath work `
  tray_app.py
if ($LASTEXITCODE -ne 0) { throw "Packaging failed" }

$exe = Join-Path (Resolve-Path -LiteralPath $DistPath).Path "Circlow.exe"
if (-not (Test-Path -LiteralPath $exe)) { throw "EXE was not produced" }
Get-Item -LiteralPath $exe | Select-Object FullName, Length, LastWriteTime
