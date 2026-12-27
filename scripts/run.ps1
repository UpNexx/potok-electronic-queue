# Запуск электронной очереди «Поток» из корня репозитория (Windows PowerShell).
# Пример: .\scripts\run.ps1 -Port 8000
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 8000
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $root "src"
Set-Location -LiteralPath $root
Write-Host "Запуск «Поток»: http://${HostAddress}:${Port}/"
& python -m queue_app.server --host $HostAddress --port $Port
