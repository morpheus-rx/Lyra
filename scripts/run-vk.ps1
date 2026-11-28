# A test run of a built game folder (-Game, default build-windows\game: `dev.py game`'s; longshot-builder's layout, the
# RomFS read in place from the .nup through the folder's lyra_romfs.idx, beside image.bin): the Vulkan back end
# (the only renderer), headless unless -Window (then it never takes focus), High priority (-Priority), muted unless
# -Sound, screenshots every -ShotEvery presents into work\runs\<name>\shots. Extra environment: -Env "A=1;B=2".
# -BuildName "what this tests": shown under the version in the menu and on the start-up screen (LONGSHOT_BUILD_NAME).
#
# Guards (the PC is the user's, and one game runs at a time): no run while Rainbow Six Siege is open, nor while
# another session's mkw.exe or lyra.exe runs (-Force overrides both); the game is stopped when its working set passes
# -MaxGB. Delete work\runs\<name>\shots once the shots are looked at: they reach gigabytes.
# -Graceful requires -Window: at the time limit ask the game to close, wait 10 s, and force only as a last resort.
# A forced stop or a game's nonzero exit makes a graceful run fail; without -Graceful, existing stop behavior stays.
param([int]$Seconds = 120, [string]$Name = "vk", [int]$ShotEvery = 300, [string]$Env = "", [switch]$Window,
      [int]$MaxGB = 10, [switch]$Force, [switch]$Sound, [string]$Game = "", [string]$Romfs = "", [string]$Priority = "High",
      [switch]$Graceful, [string]$BuildName = "")
$ErrorActionPreference = "Stop"
if ($Graceful -and -not $Window) { "-Graceful requires -Window, so the game can receive a close request"; exit 2 }
$root = Split-Path -Parent $PSScriptRoot
if (-not $Force) {
    if (Get-Process RainbowSix, RainbowSix_BE, RainbowSix_Vulkan -ErrorAction SilentlyContinue) {
        "a game is running (Rainbow Six): no test run now"; exit 2
    }
    $other = Get-Process mkw, longshot -ErrorAction SilentlyContinue
    if ($other) { "another game run is going ($(($other | ForEach-Object { "$($_.Name).exe $($_.Id)" }) -join ', ')): one at a time"; exit 2 }
}
if (-not $Game) { $Game = Join-Path $root "build-windows\game" }
# (a launcher's layout keeps the game in bin\ beside image.bin; a checkout's build has it in the folder itself)
$exe = Join-Path $Game "bin\lyra.exe"
if (-not (Test-Path $exe)) { $exe = Join-Path $Game "lyra.exe" }
$image = Join-Path $Game "image.bin"
if (-not (Test-Path $image)) { "no built game in $Game (python -I scripts/dev.py game, or -Game <folder>)"; exit 2 }
$user = Join-Path $root "work\user"
# (the profile the game plays, kept across runs: its saves\ and settings.ini, the only place the game takes them from;
# docs/dev/reference/profiles.md. Not $profile: PowerShell's own)
$gameProfile = Join-Path $root "work\profile"
$out = Join-Path $root "work\runs\$Name"
$shots = Join-Path $out "shots"
New-Item -ItemType Directory -Force $out, $user, $shots, (Join-Path $gameProfile "saves") | Out-Null
if (-not (Test-Path (Join-Path $gameProfile "profile.json"))) {
    Set-Content -Path (Join-Path $gameProfile "profile.json") -Value '{"v": 1, "name": "run-vk"}' -Encoding ascii
}
$env:LONGSHOT_PROFILE = $gameProfile
if ($Window) { Remove-Item Env:HOS_HEADLESS -ErrorAction SilentlyContinue; $env:HOS_WINDOW_NOACTIVATE = "1" } else { $env:HOS_HEADLESS = "1" }
$env:RX_VK_SHOTS = $shots
$env:RX_VK_SHOT_EVERY = "$ShotEvery"
# (test runs are silent: the user is often in a call; -Sound plays it)
if ($Sound) { Remove-Item Env:HOS_AUDIO -ErrorAction SilentlyContinue } else { $env:HOS_AUDIO = "0" }
if ($BuildName) { $env:LONGSHOT_BUILD_NAME = $BuildName } else { Remove-Item Env:LONGSHOT_BUILD_NAME -ErrorAction SilentlyContinue }
foreach ($kv in ($Env -split ";")) { if ($kv -match "^([^=]+)=(.*)$") { Set-Item -Path ("Env:" + $matches[1]) -Value $matches[2] } }
$t0 = Get-Date
# (-Romfs: a romfs folder in place of the folder's index, for a game built from an unpacked dump)
$gameArgs = @("`"$image`"", "--user", "`"$user`"") + $(if ($Romfs) { @("--romfs", "`"$Romfs`"") } else { @() })
$p = Start-Process -FilePath $exe -ArgumentList $gameArgs `
    -WorkingDirectory $out -PassThru -NoNewWindow `
    -RedirectStandardOutput (Join-Path $out "stdout.txt") -RedirectStandardError (Join-Path $out "log.txt")
try { $p.PriorityClass = $Priority } catch {}   # (High by default: the user, 2026-11-04; -Priority BelowNormal to yield)
$peak = 0
$exited = $false
for ($t = 0; $t -lt $Seconds; $t += 2) {
    if ($p.WaitForExit(2000)) { $exited = $true; break }
    try { $p.Refresh(); $mb = [int]($p.WorkingSet64 / 1MB) } catch { $mb = 0 }
    if ($mb -gt $peak) { $peak = $mb }
    if ($mb -gt $MaxGB * 1024) { "memory guard: $mb MB, stopped"; break }
}
if (-not $exited -and $Graceful) {
    "time limit: asking the game window to close"
    try {
        if ($p.CloseMainWindow()) { $exited = $p.WaitForExit(10000) }
    } catch {
        $exited = $p.HasExited
    }
}
if (-not $exited) {
    Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
    if ($Graceful) { "graceful close did not complete; the game was stopped forcibly" }
}
"peak working set: $peak MB"
$secs = [int]((Get-Date) - $t0).TotalSeconds
"run '$Name': $secs s, " + $(if ($exited) { "exited with $($p.ExitCode)" } else { "stopped after $Seconds s" })
if ($Graceful -and -not $exited) { exit 1 }
if ($Graceful) { exit $p.ExitCode }
