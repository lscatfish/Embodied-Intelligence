$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$agentsFile = Join-Path $projectRoot 'AGENTS.local.md'

if (-not (Test-Path -LiteralPath $agentsFile -PathType Leaf)) {
    throw "项目文件不存在: $agentsFile"
}

Get-Content -LiteralPath $agentsFile -Raw -Encoding UTF8
