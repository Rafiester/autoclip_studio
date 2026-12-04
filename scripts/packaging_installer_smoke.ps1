$ErrorActionPreference = 'Stop'
$ShortcutName = 'AutoClip Studio.lnk'
$DesktopLink = Join-Path ([Environment]::GetFolderPath('Desktop')) $ShortcutName
$TestGroup = 'AutoClip Studio Package Smoke'
$StartLink = Join-Path ([Environment]::GetFolderPath('Programs')) "$TestGroup\$ShortcutName"
$RegistryEntry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{16022052-DEA3-4321-B240-28D17423C827}_is1'
if ((Test-Path $DesktopLink) -or (Test-Path $StartLink) -or (Test-Path $RegistryEntry)) {
    throw 'Existing app installation or shortcut would overlap with the test.'
}
$TempBase = Join-Path $PSScriptRoot '..\runtime\temp'
New-Item -ItemType Directory -Force -Path $TempBase | Out-Null
$Destination = Join-Path (Resolve-Path $TempBase).Path ('installer-smoke-' + [guid]::NewGuid().ToString('N'))
$ArgumentLine = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /TASKS=desktopicon /GROUP="' + $TestGroup + '" /DIR="' + $Destination + '"'
$Install = Start-Process -FilePath .\release\AutoClipStudio-Setup-x64.exe -ArgumentList $ArgumentLine -WindowStyle Hidden -Wait -PassThru
if ($Install.ExitCode) { throw "Install failed with exit code $($Install.ExitCode)." }
$Uninstaller = Join-Path $Destination 'unins000.exe'
try {
    foreach ($Path in @($DesktopLink, $StartLink, $RegistryEntry, (Join-Path $Destination 'AutoClipStudio.exe'), $Uninstaller)) {
        if (!(Test-Path -LiteralPath $Path)) { throw "Expected install artifact missing: $Path" }
    }
    $InstalledHash = (Get-FileHash -LiteralPath (Join-Path $Destination 'AutoClipStudio.exe')).Hash
    if ($InstalledHash -ne (Get-FileHash -LiteralPath 'dist/windows/standalone/AutoClipStudio/AutoClipStudio.exe').Hash) {
        throw 'Installer and OneDir executables differ.'
    }
    Write-Output 'Verified installed executable, desktop and Start Menu shortcuts, and uninstall registration.'
} finally {
    $Uninstall = Start-Process -FilePath $Uninstaller -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -WindowStyle Hidden -Wait -PassThru
    if ($Uninstall.ExitCode) { throw "Uninstall failed with exit code $($Uninstall.ExitCode)." }
}
foreach ($Path in @($DesktopLink, $StartLink, $RegistryEntry, (Join-Path $Destination 'AutoClipStudio.exe'))) {
    if (Test-Path -LiteralPath $Path) { throw "Uninstall left an artifact: $Path" }
}
Write-Output 'Verified uninstall removed the executable, shortcuts, and registration.'
