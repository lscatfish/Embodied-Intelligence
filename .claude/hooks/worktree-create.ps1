# worktree-create.ps1 -- WorktreeCreate hook: create a git worktree and materialize runtime deps.
#
# Why: Claude Code's WorktreeCreate hook replaces the default git worktree behavior,
# so .worktreeinclude is NOT processed automatically. This hook reproduces the default
# git worktree creation and then copies data/calibration and junctions frontend node_modules.
#
# Rules: idempotent (reuses existing worktree); any non-blocking failure prints a warning
# and still returns the path; a blocking failure exits non-zero so Claude Code reports it.

$ErrorActionPreference = 'Stop'

$logFile = Join-Path (Join-Path $PSScriptRoot '..') 'logs\worktree-create.log'
New-Item -ItemType Directory -Force (Split-Path $logFile -Parent) | Out-Null

function Write-Log($msg) {
    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    "$ts [$env:COMPUTERNAME] $msg" | Out-File -Append -FilePath $logFile -Encoding utf8
}

try {
    Write-Log "=== WorktreeCreate hook started ==="

    # Hook input arrives as JSON on stdin.
    $raw = [Console]::In.ReadToEnd()
    Write-Log "raw input: $raw"
    $inputJson = $raw | ConvertFrom-Json
    $name = $inputJson.name
    $cwd = ($inputJson.cwd -replace '/', '\').TrimEnd('\')

    Write-Log "name=$name cwd=$cwd"

    if (-not $name) { throw "WorktreeCreate hook: missing 'name' in input JSON" }

    # Main repo root = current cwd when the hook is invoked (Claude Code invokes it from the repo root).
    $main = $cwd

    # Standard Claude Code worktree location.
    $worktreePath = Join-Path $main ".claude\worktrees\$name"
    $branchName = "worktree-$name"

    Write-Log "worktreePath=$worktreePath branchName=$branchName"

    # Determine base branch: prefer origin/main, fall back to current HEAD.
    $baseBranch = $null
    try {
        $null = git -C $main rev-parse --verify "origin/main" 2>&1
        $baseBranch = "origin/main"
        Write-Log "baseBranch=origin/main"
    } catch {
        $baseBranch = git -C $main rev-parse --abbrev-ref HEAD
        Write-Log "baseBranch=$baseBranch (fallback)"
    }

    # Create the worktree if it does not exist yet.
    if (-not (Test-Path $worktreePath)) {
        Write-Log "worktree does not exist, creating..."

        # If a leftover branch exists (no worktree attached), remove it so we can recreate cleanly.
        try {
            $null = git -C $main show-ref --verify --quiet "refs/heads/$branchName" 2>&1
            Write-Log "branch $branchName exists without worktree; deleting it"
            git -C $main branch -D "$branchName" | Out-Null
        } catch {
            Write-Log "branch $branchName does not exist (or deletion skipped)"
        }

        Write-Log "adding worktree with new branch from $baseBranch"
        git -C $main worktree add -b "$branchName" "$worktreePath" "$baseBranch" | Out-Null
    } else {
        Write-Log "worktree already exists at $worktreePath"
    }

    # worktreePath is already absolute because $main is absolute.
    Write-Log "worktreePath=$worktreePath"

    # 1) data/calibration: copy from main checkout (tests write data; keep main isolated).
    $calSrc = Join-Path $main 'data\calibration'
    $calDst = Join-Path $worktreePath 'data\calibration'
    if ((Test-Path $calSrc) -and -not (Test-Path $calDst)) {
        Write-Log "copying data/calibration"
        New-Item -ItemType Directory -Force (Join-Path $worktreePath 'data') | Out-Null
        Copy-Item -Recurse $calSrc $calDst
    } else {
        Write-Log "skip data/calibration copy (src=$calSrc exists=$(Test-Path $calSrc), dst=$calDst exists=$(Test-Path $calDst))"
    }

    # 2) frontend node_modules: junction to main checkout (read-only, avoids huge copy).
    $nmSrc = Join-Path $main 'src\embodied_agent\gui\frontend\node_modules'
    $nmDst = Join-Path $worktreePath 'src\embodied_agent\gui\frontend\node_modules'
    if ((Test-Path $nmSrc) -and -not (Test-Path $nmDst)) {
        Write-Log "creating node_modules junction"
        New-Item -ItemType Directory -Force (Split-Path $nmDst -Parent) | Out-Null
        cmd /c "mklink /J `"$nmDst`" `"$nmSrc`"" | Out-Null
    } else {
        Write-Log "skip node_modules junction (src=$nmSrc exists=$(Test-Path $nmSrc), dst=$nmDst exists=$(Test-Path $nmDst))"
    }

    # Return the absolute path so Claude Code enters this worktree.
    Write-Log "returning path: $worktreePath"
    Write-Output $worktreePath
    exit 0
} catch {
    Write-Log "ERROR: $_"
    [System.Console]::Error.WriteLine("WorktreeCreate hook failed: $_")
    exit 1
}
