# worktree-create.ps1 -- WorktreeCreate hook: create a git worktree and materialize runtime deps.
#
# Why: Claude Code's WorktreeCreate hook replaces the default git worktree behavior,
# so .worktreeinclude is NOT processed automatically. This hook reproduces the default
# git worktree creation and then copies runtime_config and junctions frontend node_modules.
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

    # worktree 统一建在 .agents\worktree 下（已 gitignore）
    $worktreePath = Join-Path $main ".agents\worktree\$name"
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

    # 1) runtime_config: copy from main checkout (worktree tests read calibration data; keep main isolated).
    $rcSrc = Join-Path $main 'runtime_config'
    $rcDst = Join-Path $worktreePath 'runtime_config'
    if ((Test-Path $rcSrc) -and -not (Test-Path $rcDst)) {
        Write-Log "copying runtime_config"
        Copy-Item -Recurse $rcSrc $rcDst
    } else {
        Write-Log "skip runtime_config copy (src=$rcSrc exists=$(Test-Path $rcSrc), dst=$rcDst exists=$(Test-Path $rcDst))"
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
