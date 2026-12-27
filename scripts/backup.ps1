# Создать резервную копию БД (Windows PowerShell).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = "1"
Set-Location -LiteralPath $root
& python scripts\backup.py @args
