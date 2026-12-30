param([Parameter(Mandatory)][string]$Installer)
$ErrorActionPreference = "Stop"
if ($env:GITHUB_ACTIONS -ne "true" -or $env:RUNNER_ENVIRONMENT -ne "github-hosted") {
    throw "Use a disposable GitHub-hosted Windows runner"
}
$target = Join-Path $env:RUNNER_TEMP "CB POS Installed"
$process = Start-Process -FilePath $Installer -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/DIR=`"$target`"") -PassThru -Wait
if ($process.ExitCode -ne 0) { throw "Install failed: $($process.ExitCode)" }
$exe = Join-Path $target "cbpos.exe"
if (!(Test-Path $exe)) { throw "Missing executable" }
$registrations = @(Get-ItemProperty "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*","HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*" |
    Where-Object { $_.PSChildName -eq "{B7E3F2A1-4D5C-6E8F-9A0B-1C2D3E4F5A6B}_is1" })
if ($registrations.Count -ne 1) { throw "Expected one uninstall entry" }
$links = Get-ChildItem ([Environment]::GetFolderPath('CommonPrograms')) -Recurse -Filter "CB POS.lnk"
$shell = New-Object -ComObject WScript.Shell
if (!($links | Where-Object { $shell.CreateShortcut($_.FullName).TargetPath -eq $exe })) { throw "Missing Start Menu shortcut" }
uv run --no-sync --with pywinauto python -X utf8 -m scripts.smoke_windows_ui "$exe"
if ($LASTEXITCODE -ne 0) { throw "Installed application failed the UI smoke test" }
uv run --no-sync python -X utf8 -m scripts.smoke_windows_upgrades "$exe"
if ($LASTEXITCODE -ne 0) { throw "Installed application failed the historical database checks" }
