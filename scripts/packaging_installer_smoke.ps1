param([switch]$VerifyUI)
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
$ShortcutName = 'AutoClip Studio.lnk'
$DesktopLink = Join-Path ([Environment]::GetFolderPath('Desktop')) $ShortcutName
$TestGroup = 'AutoClip Studio Package Smoke'
$StartLink = Join-Path ([Environment]::GetFolderPath('Programs')) "$TestGroup\$ShortcutName"
$RegistryEntry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{16022052-DEA3-4321-B240-28D17423C827}_is1'
if ((Test-Path $DesktopLink) -or (Test-Path $StartLink) -or (Test-Path $RegistryEntry)) {
    throw 'Existing app installation or shortcut would overlap with the test.'
}
$Installer = Get-ChildItem -LiteralPath (Join-Path $Root 'release') -Filter 'AutoClip-Studio-v*-Windows-x64-Setup.exe'
if (@($Installer).Count -ne 1) { throw 'Expected exactly one release installer.' }
$TestRoot = Join-Path ([IO.Path]::GetTempPath()) ('AutoClip-Studio-install-smoke-' + [guid]::NewGuid().ToString('N'))
$Destination = Join-Path $TestRoot 'program'
$DataDir = Join-Path $TestRoot 'data'
New-Item -ItemType Directory -Path $TestRoot | Out-Null
$ArgumentLine = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /TASKS=desktopicon /GROUP="' + $TestGroup + '" /DIR="' + $Destination + '"'
$Install = Start-Process -FilePath $Installer.FullName -ArgumentList $ArgumentLine -WindowStyle Hidden -Wait -PassThru
if ($Install.ExitCode) { throw "Install failed with exit code $($Install.ExitCode)." }

$Uninstaller = Join-Path $Destination 'unins000.exe'
$Executable = Join-Path $Destination 'AutoClipStudio.exe'
$App = $null
$PriorDataDir = $env:AUTOCLIP_DATA_DIR
$PriorRuntimeDir = $env:AUTOCLIP_RUNTIME_DIR
function Find-Control($Window, [string]$Name) {
    $Condition = New-Object Windows.Automation.PropertyCondition ([Windows.Automation.AutomationElement]::NameProperty, $Name)
    foreach ($Item in $Window.FindAll([Windows.Automation.TreeScope]::Descendants, $Condition)) {
        if (!$Item.Current.IsOffscreen) { return $Item }
    }
}
function Wait-Control($Window, [string]$Name) {
    for ($Attempt = 0; $Attempt -lt 40; $Attempt++) {
        $Item = Find-Control $Window $Name
        if ($Item) { return $Item }
        Start-Sleep -Milliseconds 250
    }
    throw "Visible control not found: $Name"
}
function Invoke-Control($Window, [string]$Name) {
    $Item = Wait-Control $Window $Name
    $Action = $null
    if ($Item.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$Action)) {
        $Action.Invoke()
    } elseif ($Item.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$Action)) {
        $Action.Toggle()
    } else {
        throw "No supported action for $Name"
    }
}
try {
    foreach ($Path in @($DesktopLink, $StartLink, $RegistryEntry, $Executable, $Uninstaller)) {
        if (!(Test-Path -LiteralPath $Path)) { throw "Expected install artifact missing: $Path" }
    }
    $Shell = New-Object -ComObject WScript.Shell
    foreach ($Link in @($DesktopLink, $StartLink)) {
        if ($Shell.CreateShortcut($Link).TargetPath -ne $Executable) { throw 'Incorrect shortcut target.' }
    }
    $InstalledHash = (Get-FileHash -LiteralPath $Executable).Hash
    $OneDir = Join-Path $Root 'dist/windows/standalone/AutoClipStudio/AutoClipStudio.exe'
    if ($InstalledHash -ne (Get-FileHash -LiteralPath $OneDir).Hash) {
        throw 'Installer and OneDir executables differ.'
    }
    $Forbidden = Get-ChildItem -LiteralPath $Destination -Recurse -Force | Where-Object {
        $_.Name -match '^(?:\.git|\.env|checkout_root\.txt|settings\.json|credentials\.json|pyvenv\.cfg|ffmpeg\.exe|ffprobe\.exe|deno\.exe|yt-dlp\.exe)$' -or
        $_.Extension -in '.sqlite', '.db', '.safetensors', '.mp4', '.mov', '.pfx', '.key'
    }
    if ($Forbidden) { throw "Unexpected installed files: $($Forbidden.Name -join ', ')" }

    $env:AUTOCLIP_DATA_DIR = $DataDir
    $env:AUTOCLIP_RUNTIME_DIR = Join-Path $DataDir 'runtime'
    $Worker = Join-Path $Destination 'AutoClipSetupWorker.exe'
    $WorkerOutput = & $Worker --dependency-worker --system-info
    if ($LASTEXITCODE -ne 0) { throw 'Installed dependency setup worker failed.' }
    $null = $WorkerOutput | ConvertFrom-Json
    Write-Output 'Verified installer payload, shortcut targets, and dependency setup worker.'

    $App = Start-Process -FilePath $Shell.CreateShortcut($StartLink).TargetPath -WorkingDirectory $TestRoot -PassThru
    $Log = Join-Path $DataDir 'logs/autoclip.log'
    $Ready = $false
    for ($Attempt = 0; $Attempt -lt 80; $Attempt++) {
        if ($App.HasExited) { throw "App exited before startup, with code $($App.ExitCode)." }
        if ((Test-Path $Log) -and (Select-String -LiteralPath $Log -Pattern 'Ready to create' -Quiet)) {
            $Ready = $true
            break
        }
        Start-Sleep -Milliseconds 250
    }
    if (!$Ready) { throw 'Installed app did not reach the main window.' }
    if ($VerifyUI) {
        Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
        $ProcessCondition = New-Object Windows.Automation.PropertyCondition ([Windows.Automation.AutomationElement]::ProcessIdProperty, $App.Id)
        $ClassCondition = New-Object Windows.Automation.PropertyCondition ([Windows.Automation.AutomationElement]::ClassNameProperty, 'MainWindow')
        $MainCondition = New-Object Windows.Automation.AndCondition ($ProcessCondition, $ClassCondition)
        $Window = $null
        for ($Attempt = 0; $Attempt -lt 40 -and !$Window; $Attempt++) {
            $Window = [Windows.Automation.AutomationElement]::RootElement.FindFirst([Windows.Automation.TreeScope]::Children, $MainCondition)
            if (!$Window) { Start-Sleep -Milliseconds 250 }
        }
        if (!$Window) { throw 'The main window was not accessible.' }
        $null = Wait-Control $Window 'YouTube Link'
        $null = Wait-Control $Window 'Local File'
        if (Find-Control $Window 'Manual Clipping') { throw 'Manual Clipping is visible.' }
        Invoke-Control $Window 'Settings'
        $null = Wait-Control $Window 'Save Changes'
        Invoke-Control $Window 'Project'
        Invoke-Control $Window 'Open Dependencies'
        $InstallControl = Wait-Control $Window 'Install Missing Dependencies'
        for ($Attempt = 0; $Attempt -lt 120 -and !$InstallControl.Current.IsEnabled; $Attempt++) {
            Start-Sleep -Milliseconds 250
        }
        if (!$InstallControl.Current.IsEnabled) { throw 'Install control is disabled after dependency inspection.' }
        Write-Output 'Verified Project input controls, default General page, and Dependencies installation control.'
    }
    $App.Refresh()
    if ($VerifyUI) {
        $Window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern).Close()
    } elseif (!$App.CloseMainWindow()) {
        throw 'Could not close the installed app window.'
    }
    if (!$App.WaitForExit(15000) -or $App.ExitCode) {
        throw 'Installed app did not close cleanly.'
    }
    if (!(Select-String -LiteralPath $Log -Pattern 'exited with code 0' -Quiet)) {
        throw 'Normal app shutdown was not recorded.'
    }
    Write-Output 'Verified startup and shutdown from an isolated data directory.'
} finally {
    if ($App -and !$App.HasExited) {
        if (!$App.CloseMainWindow() -or !$App.WaitForExit(15000)) { Stop-Process -Id $App.Id }
    }
    $env:AUTOCLIP_DATA_DIR = $PriorDataDir
    $env:AUTOCLIP_RUNTIME_DIR = $PriorRuntimeDir
    $Uninstall = Start-Process -FilePath $Uninstaller -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -WindowStyle Hidden -Wait -PassThru
    if ($Uninstall.ExitCode) { throw "Uninstall failed with exit code $($Uninstall.ExitCode)." }
}
foreach ($Path in @($DesktopLink, $StartLink, $RegistryEntry, $Executable)) {
    if (Test-Path -LiteralPath $Path) { throw "Uninstall left an artifact: $Path" }
}
if (!(Test-Path -LiteralPath $DataDir)) { throw 'Uninstall removed user data.' }
Write-Output "Verified uninstall and retained test data at $TestRoot"
