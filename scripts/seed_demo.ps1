# Пересоздать базу и заполнить демонстрационным рабочим днём (Windows PowerShell).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = "1"
Set-Location -LiteralPath $root
& python scripts\seed_demo.py $args
