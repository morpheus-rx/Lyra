# PIX timing captures of the game, taken by an elevated pixtool while the game runs unelevated (docs/d3d12-tools.md
# section 5.1). Start it elevated, once (the person's UAC prompt):
#
#   Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','<this script>',
#       '-Dir','<out folder>','-Runs','<the runs root of longshot_ctl.py launch>'
#
# Then run the game. For each <Dir>\cap<N>.go that appears (N = 1..Count; the walk driver's touch:<Dir>/cap<N>.go), it takes
# the game's pid from the newest run's manifest.json, checks that it is a running longshot.exe, and takes a capture of <Ms>
# ms into <Dir>\cap<N>.wpix with the newest PIX in Program Files. It ends after the last capture, when <Dir>\stop exists, or
# after <Minutes>. Its log: <Dir>\helper.log; <Dir>\ready says it started.
param([Parameter(Mandatory)][string]$Dir, [Parameter(Mandatory)][string]$Runs, [int]$Count = 3, [int]$Ms = 3000,
      [int]$Minutes = 25)
$pix = Get-ChildItem (Join-Path $env:ProgramFiles 'Microsoft PIX') -Directory |
    Sort-Object { [version]($_.Name -replace '[^0-9.]', '') } | Select-Object -Last 1
$pixtool = Join-Path $pix.FullName 'pixtool.exe'
$log = Join-Path $Dir 'helper.log'
function Write-Line([string]$s) { "$(Get-Date -Format 'HH:mm:ss.fff') $s" | Out-File $log -Append -Encoding utf8 }
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
Write-Line "started, elevated: $admin, $pixtool"
New-Item -ItemType File (Join-Path $Dir 'ready') -Force | Out-Null
$deadline = (Get-Date).AddMinutes($Minutes)
for ($n = 1; $n -le $Count; $n++) {
    $go = Join-Path $Dir "cap$n.go"
    while (-not (Test-Path $go)) {
        if ((Get-Date) -gt $deadline -or (Test-Path (Join-Path $Dir 'stop'))) { Write-Line "stopped before cap$n"; exit 0 }
        Start-Sleep -Milliseconds 200
    }
    Write-Line "cap${n}: trigger seen"
    $run = Get-ChildItem $Runs -Directory -Filter 'run-*' | Sort-Object CreationTime -Descending | Select-Object -First 1
    $gamePid = [int]((Get-Content (Join-Path $run.FullName 'manifest.json') -Raw | ConvertFrom-Json).pid)
    $p = Get-Process -Id $gamePid -ErrorAction SilentlyContinue
    if (-not $p -or $p.ProcessName -ne 'longshot') { Write-Line "cap${n}: pid $gamePid is not a running longshot.exe: skipped"; continue }
    Write-Line "cap${n}: attaching to pid $gamePid ($($run.Name))"
    $out = Join-Path $Dir "cap$n.wpix"
    & $pixtool "--log-file=$(Join-Path $Dir "pixtool$n.log")" attach $gamePid take-new-timing-capture $out "--duration=$Ms" *>> (Join-Path $Dir "pixtool$n.out")
    Write-Line "cap${n}: pixtool exit $LASTEXITCODE, $((Get-Item $out -ErrorAction SilentlyContinue).Length) bytes"
}
Write-Line "done"
