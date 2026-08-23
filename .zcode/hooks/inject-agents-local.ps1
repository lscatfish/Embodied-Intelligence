# SessionStart hook: inject <project-root>/AGENTS.local.md into the conversation.
# NOTE: keep this script pure ASCII. Windows PowerShell 5.1 decodes BOM-less .ps1
# files as ANSI, so any non-ASCII literal (even in comments) turns into mojibake.
# The file content itself is read with -Encoding UTF8 and stays intact.
# Exits silently when the file is missing (it is gitignored; clones are unaffected).
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

$root = $env:ZCODE_PROJECT_DIR
if (-not $root) { $root = $env:CLAUDE_PROJECT_DIR }
if (-not $root) { exit 0 }

$path = Join-Path $root "AGENTS.local.md"
if (-not (Test-Path $path)) { exit 0 }

$content = Get-Content -Raw -Encoding UTF8 $path
if ([string]::IsNullOrWhiteSpace($content)) { exit 0 }

$payload = @{
    additionalContext = "Contents of AGENTS.local.md (personal local config, not committed to git):`n`n$content"
}
ConvertTo-Json -InputObject $payload -Compress
exit 0
