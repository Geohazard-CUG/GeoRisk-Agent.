param(
    [string]$ProfileName = "default"
)

$ErrorActionPreference = "Stop"
$pluginSource = $PSScriptRoot
$profilesRoot = Join-Path $env:APPDATA "QGIS\QGIS3\profiles"
$profileRoot = Join-Path $profilesRoot $ProfileName
$pluginsRoot = Join-Path $profileRoot "python\plugins"
$target = Join-Path $pluginsRoot "landslide_ai_qgis"

if (-not (Test-Path -LiteralPath $profileRoot -PathType Container)) {
    $available = Get-ChildItem -LiteralPath $profilesRoot -Directory -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty Name
    throw "QGIS 配置 '$ProfileName' 不存在。可用配置：$($available -join ', ')"
}

if (-not (Test-Path -LiteralPath $pluginsRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $pluginsRoot | Out-Null
}

if (Test-Path -LiteralPath $target) {
    $existing = Get-Item -LiteralPath $target -Force
    if ($existing.LinkType -eq "Junction") {
        Write-Host "开发目录连接已经存在：$target"
        Write-Host "目标：$($existing.Target)"
        exit 0
    }
    throw "目标已存在且不是目录连接，请先手工检查：$target"
}

New-Item -ItemType Junction -Path $target -Target $pluginSource | Out-Null
Write-Host "已创建开发目录连接：$target"
Write-Host "源目录：$pluginSource"
Write-Host "现在重启 QGIS，在插件管理器中启用 Landslide AI Agent。"

