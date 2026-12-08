#Requires -Version 5.1
<#
.SYNOPSIS
    Lumine2 Windows 一键部署脚本（纯原生 Windows，不需要 WSL2 / Visual Studio / CUDA Toolkit）

.DESCRIPTION
    自动完成：环境检查 -> 安装 uv -> 用 ModelScope 下载模型 -> 装服务端（torch cu130 + SM120 内核）
    -> GPU 冒烟测试 -> 装客户端。

    镜像策略（针对国内网络，可改）：
      - PyPI   : 清华 TUNA（官方源实测仅 ~22KB/s）
      - 模型   : ModelScope（huggingface.co 不可达、hf-mirror 会 429）

    脚本是幂等的：已经装好的步骤会自动跳过，可以反复运行。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install-windows.ps1

.EXAMPLE
    # 模型已经下好了，只装服务端 + 客户端
    .\install-windows.ps1 -ModelDir "D:\models\Lumine2" -SkipModel

.EXAMPLE
    # 只看要做什么，不实际执行
    .\install-windows.ps1 -DryRun
#>
[CmdletBinding()]
param(
    # Lumine2 仓库根目录（含 client/ 和 server/）。默认取本脚本的上一级目录。
    [string]$Root,
    # 模型存放目录
    [string]$ModelDir = "C:\models\Lumine2",
    # PyPI 镜像
    [string]$PyPiMirror = "https://pypi.tuna.tsinghua.edu.cn/simple",
    # 跳过模型下载
    [switch]$SkipModel,
    # 跳过服务端
    [switch]$SkipServer,
    # 跳过客户端
    [switch]$SkipClient,
    # 下载完模型后保留 .git（默认删除，可省约 18GB）
    [switch]$KeepGitHistory,
    # 只打印计划，不执行
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$TotalSteps = 6

function Write-Step([int]$n, [string]$text) { Write-Host "`n[$n/$TotalSteps] $text" -ForegroundColor Cyan }
function Write-Ok([string]$t)   { Write-Host "  [OK]   $t" -ForegroundColor Green }
function Write-Warn2([string]$t){ Write-Host "  [WARN] $t" -ForegroundColor Yellow }
function Write-Fail([string]$t) { Write-Host "  [FAIL] $t" -ForegroundColor Red }
function Write-Plan([string]$t) { Write-Host "  (dry)  $t" -ForegroundColor DarkGray }

function Invoke-Native {
    param([string]$Program, [string[]]$Arguments)
    if ($DryRun) { Write-Plan "$Program $($Arguments -join ' ')"; return }
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program 执行失败（exit $LASTEXITCODE）" }
}

# ---------------------------------------------------------------- 1. 环境检查
Write-Step 1 "环境检查 / Preflight"

if (-not [Environment]::Is64BitOperatingSystem -or $env:OS -ne 'Windows_NT') {
    throw "需要 64 位 Windows。"
}
Write-Ok "Windows x64"

# 仓库根目录
if (-not $Root) {
    $candidate = Split-Path -Parent $PSScriptRoot
    if (Test-Path (Join-Path $candidate 'client')) { $Root = $candidate }
}
if (-not $Root -or -not (Test-Path (Join-Path $Root 'client')) -or -not (Test-Path (Join-Path $Root 'server'))) {
    throw "找不到 Lumine2 仓库（需包含 client/ 和 server/）。用 -Root <路径> 指定。"
}
$Root = (Resolve-Path -LiteralPath $Root).ProviderPath
Write-Ok "仓库: $Root"

# 显卡
$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $nvidiaSmi) {
    Write-Fail "未找到 nvidia-smi：请先安装 NVIDIA 显卡驱动"
    throw "缺少 NVIDIA 驱动"
}
if (-not $DryRun) {
    $gpuLine = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Select-Object -First 1
    if (-not $gpuLine) { throw "nvidia-smi 无法读取到 GPU" }
    Write-Ok "GPU: $gpuLine"
    $smLine = & nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>$null | Select-Object -First 1
    if ($smLine) { Write-Ok "计算能力: $smLine（需要 8.9 或以上）" }
}

# 磁盘空间
$needGB = 0
if (-not $SkipModel)  { $needGB += 20 }
if (-not $SkipServer) { $needGB += 8 }
if (-not $SkipClient) { $needGB += 2 }
$drive = (Split-Path -Qualifier $ModelDir).TrimEnd(':')
$freeGB = [math]::Round((Get-PSDrive $drive).Free / 1GB, 1)
Write-Host "  磁盘 $drive`: 剩余 ${freeGB} GB，本次大约需要 ${needGB} GB" -ForegroundColor DarkGray
if ($freeGB -lt $needGB) { throw "磁盘空间不足：$drive 需要约 ${needGB} GB，当前 ${freeGB} GB" }
Write-Ok "磁盘空间足够"

# ---------------------------------------------------------------- 2. uv
Write-Step 2 "检查 uv / Ensure uv"

$uv = (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $uv) {
    $uvLocal = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $uvLocal) {
        $uv = $uvLocal
    } else {
        Write-Warn2 "未安装 uv，正在安装..."
        if ($DryRun) {
            Write-Plan "irm https://astral.sh/uv/install.ps1 | iex"
        } else {
            Invoke-Expression "irm https://astral.sh/uv/install.ps1 | iex"
            $uv = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
            if (-not (Test-Path $uv)) { throw "uv 安装失败" }
        }
    }
}
if ($uv) { Write-Ok "uv: $uv" }

# ---------------------------------------------------------------- 3. 模型
Write-Step 3 "模型 / Model"

if ($SkipModel) {
    Write-Ok "已跳过（-SkipModel）"
} else {
    New-Item -ItemType Directory -Path (Split-Path -Parent $ModelDir) -Force | Out-Null

    $needClone = $true
    if (Test-Path (Join-Path $ModelDir 'config.json')) {
        Write-Warn2 "$ModelDir 已存在，检查完整性..."
        $needClone = $false
    }

    if ($needClone) {
        $git = (Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        if (-not $git) { throw "需要 git：winget install --id Git.Git -e" }
        if (-not $DryRun) {
            & git lfs version 2>$null
            if ($LASTEXITCODE -ne 0) { Write-Warn2 "未检测到 git-lfs，大文件可能不会被拉取" }
        }
        Write-Host "  从 ModelScope 克隆（约 19GB，可中断后重跑续传）..." -ForegroundColor DarkGray
        Invoke-Native $git @('clone', 'https://www.modelscope.cn/LumineResearch/Lumine2.git', $ModelDir)
    }

    # 完整性校验
    if (-not $DryRun) {
        $cfg = Join-Path $ModelDir 'config.json'
        if (-not (Test-Path $cfg)) { throw "模型不完整：缺少 config.json（目录: $ModelDir）" }
        $idxPath = Join-Path $ModelDir 'model.safetensors.index.json'
        if (Test-Path $idxPath) {
            $idx = Get-Content -Raw -Encoding UTF8 $idxPath | ConvertFrom-Json
            $shards = $idx.weight_map.PSObject.Properties.Value | Sort-Object -Unique
            foreach ($s in $shards) {
                $p = Join-Path $ModelDir $s
                if (-not (Test-Path $p)) { throw "模型不完整：缺少分片 $s" }
                $gb = [math]::Round((Get-Item $p).Length / 1GB, 2)
                if ($gb -lt 0.5) { throw "分片 $s 只有 ${gb}GB，可能是 LFS 指针未拉取（在目录内执行 git lfs pull）" }
                Write-Ok "$s  ${gb} GB"
            }
        }
        Write-Ok "模型校验通过: $ModelDir"

        # 删除 .git 省空间
        $gitDir = Join-Path $ModelDir '.git'
        if (-not $KeepGitHistory -and (Test-Path $gitDir)) {
            $sizeGB = [math]::Round(((Get-ChildItem $gitDir -Recurse -Force -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum) / 1GB, 1)
            Remove-Item $gitDir -Recurse -Force -ErrorAction SilentlyContinue
            Write-Ok "已删除 .git（释放约 ${sizeGB} GB）"
        }
    }
}

# ---------------------------------------------------------------- 4. 服务端
Write-Step 4 "服务端 / Server（torch cu130 + SM120 内核）"

if ($SkipServer) {
    Write-Ok "已跳过（-SkipServer）"
} else {
    $serverDir = Join-Path $Root 'server'
    $venvDir = Join-Path $serverDir '.venv-windows'
    $py = Join-Path $venvDir 'Scripts\python.exe'
    $cache = Join-Path $serverDir '.install-cache\windows'

    if (-not (Test-Path $py)) {
        Write-Host "  创建 Python 3.13 虚拟环境..." -ForegroundColor DarkGray
        Invoke-Native $uv @('venv', '--python', '3.13', $venvDir)
    }
    Write-Ok "venv: $venvDir"

    # 复用项目自带的缓存重定向，避免重复编译内核
    $envVars = @{
        UV_CACHE_DIR         = "$cache\uv"
        TRITON_CACHE_DIR     = "$cache\triton"
        TORCH_EXTENSIONS_DIR = "$cache\torch-extensions"
        CUDA_CACHE_PATH      = "$cache\cuda"
        HF_HOME              = "$cache\huggingface"
        UV_PYTHON_INSTALL_DIR= "$cache\python"
    }
    foreach ($k in $envVars.Keys) {
        if (-not [Environment]::GetEnvironmentVariable($k)) {
            New-Item -ItemType Directory -Path $envVars[$k] -Force | Out-Null
            [Environment]::SetEnvironmentVariable($k, $envVars[$k], 'Process')
        }
    }

    $hasTorch = $false
    if (-not $DryRun) {
        & $py -c "import torch" 2>$null
        $hasTorch = ($LASTEXITCODE -eq 0)
    }
    if ($hasTorch) {
        Write-Ok "torch 已安装，跳过"
    } else {
        Write-Host "  安装 torch 2.12.0+cu130（约 1.8GB，实测 20+ 分钟）..." -ForegroundColor DarkGray
        Invoke-Native $uv @(
            'pip', 'install', '--python', $py,
            '--index-url', 'https://download.pytorch.org/whl/cu130',
            'torch==2.12.0+cu130', 'torchvision==0.27.0+cu130'
        )
    }

    Write-Host "  安装 sash 及其余依赖（走镜像）..." -ForegroundColor DarkGray
    Invoke-Native $uv @('pip', 'install', '--python', $py, '--editable', $serverDir, '--default-index', $PyPiMirror)

    # GPU 冒烟测试
    if (-not $DryRun) {
        Write-Host "  GPU 冒烟测试（首次编译 SM120 内核，约 45~70 秒）..." -ForegroundColor DarkGray
        $smokeOut = & $py -X utf8 -m sash.check_install --smoke 2>&1 | Out-String
        Write-Host $smokeOut -ForegroundColor DarkGray
        if ($LASTEXITCODE -ne 0) { throw "GPU 冒烟测试失败" }
        if ($smokeOut -notmatch '"gpu_smoke"\s*:\s*"passed"') { throw "冒烟测试未通过：gpu_smoke 不是 passed" }
        if ($smokeOut -notmatch '"sm120_fmha_smoke"\s*:\s*"passed"') { Write-Warn2 "sm120_fmha_smoke 未通过（非 RTX 50 系可忽略）" }
        Write-Ok "GPU 冒烟测试通过"
    }
}

# ---------------------------------------------------------------- 5. 客户端
Write-Step 5 "客户端 / Client"

if ($SkipClient) {
    Write-Ok "已跳过（-SkipClient）"
} else {
    $clientDir = Join-Path $Root 'client'
    $venvDir = Join-Path $clientDir '.venv'
    $py = Join-Path $venvDir 'Scripts\python.exe'

    if (-not (Test-Path $py)) {
        Write-Host "  创建客户端环境..." -ForegroundColor DarkGray
        Invoke-Native $uv @('venv', '--python', '3.13', '--seed', $venvDir)
    }
    Write-Host "  安装客户端依赖（走镜像）..." -ForegroundColor DarkGray
    Invoke-Native $uv @('pip', 'install', '--python', $py, '--editable', $clientDir, '--default-index', $PyPiMirror)

    if (-not $DryRun) {
        & $py -m lumine2_client --help > $null 2>&1
        if ($LASTEXITCODE -ne 0) { throw "客户端入口检查失败" }
        Write-Ok "客户端入口正常"
    }
}

# ---------------------------------------------------------------- 6. 完成
Write-Step 6 "完成 / Done"

Write-Host @"

下一步 / Next steps
-------------------
1) 启动服务端（保持这个窗口开着）:
   cd "$Root\server"
   powershell -ExecutionPolicy Bypass -File .\start.ps1 -ModelPath "$ModelDir" -ServerHost 127.0.0.1 --idle-reset-secs 3600
   等到 "Uvicorn running on http://127.0.0.1:8000"

2) 打开游戏到可操作画面（关掉所有菜单/面板），然后启动客户端:
   cd "$Root\client"
   `$env:MODEL_API_URL="http://127.0.0.1:8000/v1/chat/completions"
   .\.venv\Scripts\python.exe run.py --game <游戏名> --max-steps 0 --start-delay 5

3) 随时按 Ctrl+F12 停止客户端；服务端用 Ctrl+C 停止（释放显存）
"@ -ForegroundColor White
