# Home Assistant's SSH key can only run this file, so these words are all it can do on the PC.
$word = $env:SSH_ORIGINAL_COMMAND

# Programs need a desktop to open on. Home Assistant asks again until somebody is signed in.
if ($word -in 'lock', 't3-code', 'race' -and -not (Get-Process explorer -ErrorAction SilentlyContinue)) {
    'Nobody is signed in yet'
    exit 3
}

function Open-Program($task, $process) {
    # A second copy shows an "already running" window, so leave open programs alone.
    if ($process -and (Get-Process $process -ErrorAction SilentlyContinue)) { return }
    schtasks /run /tn "\PC remote\$task"
}

switch ($word) {
    'off' { shutdown /s /t 60 /c 'The PC turns off in 60 seconds. Save your work. To keep it on, switch it back on in Home Assistant.' }
    'restart' { shutdown /r /t 60 /c 'The PC restarts in 60 seconds. Save your work.' }
    'cancel' { shutdown /a }
    'lock' { Open-Program 'Lock' }
    't3-code' { Open-Program 'T3 Code' }
    'race' {
        Open-Program 'MOZA Pit House' 'MOZA Pit House*'
        Open-Program 'CrewChief' 'CrewChiefV4'
        Open-Program 'iRacing' 'iRacingUI'
    }
    default {
        'Unknown word'
        exit 2
    }
}
exit $LASTEXITCODE
