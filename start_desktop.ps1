$ErrorActionPreference = 'Stop'
& python (Join-Path $PSScriptRoot 'fow_app.py') @args
exit $LASTEXITCODE
