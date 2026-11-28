param(
    [string]$Ip = $env:POCKETSERVER_IP,
    [int]$Port = $(if ($env:POCKETSERVER_SSH_PORT) { [int]$env:POCKETSERVER_SSH_PORT } else { 8022 }),
    [string]$User = $env:POCKETSERVER_SSH_USER,
    [ValidateSet("ssh", "upload", "download")]
    [string]$Action = "ssh",
    [string]$LocalPath = "",
    [string]$RemotePath = "~/"
)

$ErrorActionPreference = "Stop"

# Load .env from repo root if present
$envFile = Join-Path $PSScriptRoot "..\..\.env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]+)=(.*)$') {
            $k = $matches[1].Trim()
            $v = $matches[2].Trim()
            if (-not (Get-Item "env:$k" -ErrorAction SilentlyContinue)) {
                Set-Item "env:$k" $v
            }
        }
    }
    if (-not $Ip) { $Ip = $env:POCKETSERVER_IP }
    if (-not $User) { $User = $env:POCKETSERVER_SSH_USER }
    if ($env:POCKETSERVER_SSH_PORT) { $Port = [int]$env:POCKETSERVER_SSH_PORT }
}

if (-not $Ip) {
    $Ip = Read-Host "Enter your phone server IP (e.g. 192.168.1.100)"
}
if (-not $User) { $User = "server" }

switch ($Action) {
    "ssh" {
        Write-Host "Connecting to PocketServer ($Ip`:$Port)..." -ForegroundColor Cyan
        ssh -p $Port -o ServerAliveInterval=30 -o ServerAliveCountMax=3 "$User@$Ip"
    }
    "upload" {
        if (-not $LocalPath) {
            Write-Host "Usage: .\connect.ps1 -Action upload -LocalPath .\file.txt [-RemotePath ~/]" -ForegroundColor Yellow
            exit 1
        }
        Write-Host "Uploading $LocalPath -> ${Ip}:$RemotePath ..." -ForegroundColor Cyan
        scp -P $Port -r $LocalPath "${User}@${Ip}:$RemotePath"
    }
    "download" {
        if (-not $RemotePath -or $RemotePath -eq "~/") {
            Write-Host "Usage: .\connect.ps1 -Action download -RemotePath ~/file.txt [-LocalPath .\]" -ForegroundColor Yellow
            exit 1
        }
        if (-not $LocalPath) { $LocalPath = ".\" }
        Write-Host "Downloading ${Ip}:$RemotePath -> $LocalPath ..." -ForegroundColor Cyan
        scp -P $Port -r "${User}@${Ip}:$RemotePath" $LocalPath
    }
}
