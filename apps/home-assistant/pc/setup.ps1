# Runs on the desktop PC, not on the server. Needs OpenSSH Server and an administrator. Safe to run again.
param(
    [Parameter(Mandatory)] [string] $PublicKey, # Home Assistant's key
    [Parameter(Mandatory)] [string] $From       # The server's address, so the key works from nowhere else
)
$ErrorActionPreference = 'Stop'

# Only administrators can change files in this folder
$script = "$env:ProgramData\ssh\pc-remote.ps1"
Copy-Item "$PSScriptRoot\remote.ps1" $script

# A program started over SSH stays invisible. A task opens it on the desktop of the signed-in user.
function Add-Task($name, $program, $arguments) {
    Register-ScheduledTask -Force -TaskPath '\PC remote\' -TaskName $name `
        -Action (New-ScheduledTaskAction -Execute $program -Argument $arguments) `
        -Principal (New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive) | Out-Null
}
Add-Task 'Lock' 'rundll32.exe' 'user32.dll,LockWorkStation'
Add-Task 'T3 Code' 'explorer.exe' '"%APPDATA%\Microsoft\Windows\Start Menu\Programs\T3 Code (Nightly).lnk"'
Add-Task 'MOZA Pit House' 'explorer.exe' '"%ProgramData%\Microsoft\Windows\Start Menu\Programs\MOZA\MOZA Pit House.lnk"'
Add-Task 'CrewChief' 'explorer.exe' '"%ProgramData%\Microsoft\Windows\Start Menu\Programs\CrewChiefV4.lnk"'
Add-Task 'iRacing' 'explorer.exe' '"steam://rungameid/266410"'

$keys = "$env:ProgramData\ssh\administrators_authorized_keys"
if (-not (Select-String -Path $keys -SimpleMatch $PublicKey -Quiet)) {
    # Without a line break the new key would end up inside the last one and break both
    if ((Get-Content $keys -Raw) -notmatch '\n$') { Add-Content $keys '' -Encoding ascii }
    Add-Content $keys "restrict,from=`"$From`",command=`"powershell -NoProfile -ExecutionPolicy Bypass -File $script`" $PublicKey" -Encoding ascii
}
