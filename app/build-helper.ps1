<#
 Builds the helper exe (live/helper_main.py) with PyInstaller and places it where Tauri expects the
 external binary: src-tauri/binaries/laneview-helper-<target triple>.exe.
 -Python  python with PyInstaller installed (default: python on PATH)
 -Pages   site pages to bundle (default index.html, which is the whole site)
#>
param(
    [string]$Python = "python",
    [string[]]$Pages = @("index.html")
)
$ErrorActionPreference = "Stop"
$Pages = @($Pages | ForEach-Object { $_ -split "," })
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $PSScriptRoot "src-tauri\binaries"
$work = Join-Path $PSScriptRoot "src-tauri\target\helper-build"
New-Item -ItemType Directory -Force $out, $work | Out-Null
$triple = ((& rustc -vV) | Select-String '^host: (.+)$').Matches[0].Groups[1].Value
$args = @("-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console",
          "--name", "laneview-helper", "--icon", (Join-Path $root "live\app.ico"),
          "--paths", (Join-Path $root "live"),
          "--distpath", $work, "--workpath", (Join-Path $work "w"), "--specpath", $work)
$stamp = Join-Path $work "build-info.txt"
[IO.File]::WriteAllText($stamp, (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd HH:mm:ss") + " UTC")
$args += @("--add-data", ($stamp + ";."))
foreach ($p in $Pages) { $args += @("--add-data", ((Join-Path $root "site\$p") + ";site")) }
$args += (Join-Path $root "live\helper_main.py")
& $Python @args
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Copy-Item -Force (Join-Path $work "laneview-helper.exe") (Join-Path $out "laneview-helper-$triple.exe")
Write-Host "helper: $out\laneview-helper-$triple.exe"
