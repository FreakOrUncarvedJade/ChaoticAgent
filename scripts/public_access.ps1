# ============================================================
# ChaoticAgent 远程访问入口
#   tailscale  : 任意地点访问（仅同一 tailnet 的设备，推荐）
#   cloudflare : 临时公网链接（Cloudflare Quick Tunnel，链接随进程结束失效）
#   both       : 先开 Tailscale，再开临时公网链接
#
# 只暴露前端端口 8080；切勿转发 8000-8007、55432、55433 等服务与数据库端口。
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode tailscale
#   powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode cloudflare
#   powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode both -Port 8080
# ============================================================
param(
    [ValidateSet('tailscale', 'cloudflare', 'both')]
    [string]$Mode = 'cloudflare',

    [int]$Port = 8080,

    # 下载 cloudflared 或访问 GitHub 时的代理，例如 http://127.0.0.1:7897
    [string]$Proxy = $env:HTTPS_PROXY
)

$ErrorActionPreference = 'Stop'

function Test-Frontend {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 5
        return $resp.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Resolve-Tailscale {
    $cmd = Get-Command tailscale.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $fallback = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
    if (Test-Path $fallback) { return $fallback }
    return $null
}

function Start-TailscaleServe {
    $ts = Resolve-Tailscale
    if (-not $ts) {
        throw '未找到 tailscale，请先安装并登录：https://tailscale.com/download'
    }

    $status = (& $ts status 2>&1 | Out-String)
    if ($status -match 'offline') {
        throw 'Tailscale 当前为 offline，请先打开 Tailscale 登录并连接。'
    }

    & $ts serve --bg $Port
    if ($LASTEXITCODE -ne 0) {
        throw 'tailscale serve 启动失败：需要已登录，且 tailnet 已启用 HTTPS 证书（MagicDNS + HTTPS）。'
    }

    $dns = ''
    try {
        $json = (& $ts status --json | Out-String) | ConvertFrom-Json
        $dns = ($json.Self.DNSName -replace '\.$', '')
    } catch { }

    if ($dns) {
        Write-Host "Tailscale 远程地址: https://$dns/  （仅同一 tailnet 的设备可访问）" -ForegroundColor Green
    }
    Write-Host '停止 Tailscale 入口: tailscale serve reset'
}

function Resolve-Cloudflared {
    $cmd = Get-Command cloudflared.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    $dir = Join-Path $env:LOCALAPPDATA 'cloudflared'
    $exe = Join-Path $dir 'cloudflared.exe'
    if (Test-Path $exe) { return $exe }

    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $url = 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe'

    $oldHttp = $env:HTTP_PROXY
    $oldHttps = $env:HTTPS_PROXY
    if ($Proxy) {
        $env:HTTP_PROXY = $Proxy
        $env:HTTPS_PROXY = $Proxy
    }
    Write-Host "下载 cloudflared: $url"
    try {
        Invoke-WebRequest -Uri $url -OutFile $exe -UseBasicParsing
    } finally {
        $env:HTTP_PROXY = $oldHttp
        $env:HTTPS_PROXY = $oldHttps
    }
    return $exe
}

function Start-QuickTunnel {
    $exe = Resolve-Cloudflared
    Write-Host '正在启动 Cloudflare 临时公网隧道...' -ForegroundColor Cyan
    Write-Host '链接会打印在下方（形如 https://xxx.trycloudflare.com）；Ctrl+C 结束，链接随即失效。'
    Write-Host '注意：拿到链接的人都能打开登录页，请先确认管理员账号与密钥配置。'
    & $exe tunnel --url "http://127.0.0.1:$Port" --no-autoupdate
}

if (-not (Test-Frontend)) {
    Write-Warning "http://127.0.0.1:$Port/ 未就绪。请先在仓库根目录执行: docker compose up -d --build"
}

if ($Mode -in @('tailscale', 'both')) {
    Start-TailscaleServe
}

if ($Mode -in @('cloudflare', 'both')) {
    Start-QuickTunnel
}