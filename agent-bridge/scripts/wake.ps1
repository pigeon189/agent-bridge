# Native arguments are forwarded as values, never evaluated as shell code.
$taskConfigPath = Join-Path (Split-Path -Parent $PSScriptRoot) 'local.json'
$taskPython = $null
if (Test-Path -LiteralPath $taskConfigPath) {
    $taskConfig = Get-Content -LiteralPath $taskConfigPath -Raw -Encoding utf8 | ConvertFrom-Json
    if ($taskConfig.python -and (Test-Path -LiteralPath $taskConfig.python)) { $taskPython = $taskConfig.python }
}
if (-not $taskPython) {
    $taskCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($taskCommand) { $taskPython = $taskCommand.Source }
}
if (-not $taskPython) { Write-Error 'Python 3.10+ is required. Set python in local.json.'; exit 2 }
& $taskPython (Join-Path $PSScriptRoot 'wake.py') @args
exit $LASTEXITCODE
