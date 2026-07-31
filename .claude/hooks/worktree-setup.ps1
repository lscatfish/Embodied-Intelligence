# worktree-setup.ps1 -- SessionStart / CwdChanged hook: materialize runtime deps into worktrees
#
# Why: a worktree is a clean git checkout; gitignored runtime deps are missing and
# cause false test failures (e2e smoke test reads data/calibration). This hook
# provisions them when a session enters a worktree.
#
# Rules: only acts inside <repo>\.claude\worktrees\*; every step is idempotent
# (skips when target exists); any failure prints a warning and exits 0 -- never blocks.

$ErrorActionPreference = 'Stop'

try {
    # Hook input arrives as JSON on stdin (contains session cwd); fall back to process cwd
    $cwd = $null
    try {
        $raw = [Console]::In.ReadToEnd()
        if ($raw) { $cwd = ($raw | ConvertFrom-Json).cwd }
    } catch { }
    if (-not $cwd) { $cwd = (Get-Location).Path }
    $cwd = ($cwd -replace '/', '\').TrimEnd('\')

    # Not inside a worktree -> nothing to do
    if ($cwd -notmatch [regex]::Escape('.claude\worktrees\')) { exit 0 }

    # Main repo root = three levels up (<root>\.claude\worktrees\<name>)
    # Split-Path is lexical; Join-Path '..\..' + Resolve-Path is unreliable in PS 5.1
    $main = Split-Path (Split-Path (Split-Path $cwd -Parent) -Parent) -Parent
    $done = @()

    # 1) data/calibration: required by e2e smoke tests (gitignored).
    #    Copy (not junction) -- tests write data; keep the main checkout isolated.
    $calSrc = Join-Path $main 'data\calibration'
    $calDst = Join-Path $cwd 'data\calibration'
    if ((Test-Path $calSrc) -and -not (Test-Path $calDst)) {
        New-Item -ItemType Directory -Force (Join-Path $cwd 'data') | Out-Null
        Copy-Item -Recurse $calSrc $calDst
        $done += 'data/calibration copied'
    }

    # 2) frontend node_modules: needed by npm run build.
    #    Junction to main checkout (build only reads it; avoids a huge copy).
    $nmSrc = Join-Path $main 'src\embodied_agent\gui\frontend\node_modules'
    $nmDst = Join-Path $cwd 'src\embodied_agent\gui\frontend\node_modules'
    if ((Test-Path $nmSrc) -and -not (Test-Path $nmDst)) {
        New-Item -ItemType Directory -Force (Split-Path $nmDst -Parent) | Out-Null
        cmd /c "mklink /J `"$nmDst`" `"$nmSrc`"" | Out-Null
        if (Test-Path $nmDst) { $done += 'node_modules junctioned' }
    }

    # Note: .venv is NOT materialized (hardcoded paths make copies broken).
    # Run tests with the main venv python; pytest pythonpath=["src"] resolves
    # sources relative to the worktree rootdir.
    if ($done.Count -gt 0) {
        Write-Output "worktree-setup: $($done -join '; '). Run tests: & `"$main\.venv\Scripts\python.exe`" -m pytest tests/"
    }
    exit 0
} catch {
    Write-Output "worktree-setup failed (non-blocking): $_"
    exit 0
}

