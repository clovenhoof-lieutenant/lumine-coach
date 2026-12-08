# 把 MCP 服务器路径写进插件的 patch（一次性）
# Fills __MCP_SERVER_PATH__ with this checkout's absolute path.
[CmdletBinding()]
param(
    [string]$Python = "py"
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$server = Join-Path (Split-Path -Parent $here) 'prompt-evolve\mcp_server.py'
if (-not (Test-Path -LiteralPath $server)) {
    throw "找不到 mcp_server.py: $server"
}
$serverFwd = $server.Replace('\', '/')

$template = Join-Path $here 'cordis.patch.yml.template'
$patch = Join-Path $here 'cordis.patch.yml'
if (-not (Test-Path -LiteralPath $template)) {
    throw "找不到模板: $template"
}
$text = [System.IO.File]::ReadAllText($template, [System.Text.Encoding]::UTF8)
$updated = $text.Replace('__MCP_SERVER_PATH__', $serverFwd)
[System.IO.File]::WriteAllText($patch, $updated, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "已生成 $patch" -ForegroundColor Green
Write-Host "  服务器路径: $serverFwd" -ForegroundColor Gray

# 快速自检：解释器能不能起来
try {
    $ver = & $Python -3 --version 2>&1
    Write-Host "Python: $ver" -ForegroundColor Green
} catch {
    Write-Warning "无法运行 `"$Python -3`"，请在 DSH 里把 cordis.patch.yml 的 command 改成你的解释器路径"
}

Write-Host @"

下一步 / Next
-------------
1) 在 DSH 里安装这个目录（任选一种）：
   - 让 DSH 执行：plugin_manager install_bundle，target = "$here"
   - 或打开 DSH 的 Plugins → Add plugin → 选这个目录
2) 新开一个会话，确认出现 mcp__lumine2prompt__* 工具
3) 试第一句：
   "列出 C:\Users\<你>\Lumine2\client\execution_data 下最近的日志，
    分析最新一局，告诉我它卡在哪、该改哪条提示词。"

注意：安装后建议重启 DSH（bundle 的 MCP 服务器在启动时拉起）。
"@ -ForegroundColor White
