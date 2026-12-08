# Lumine Coach

一个 9B 的游戏智能体在 Windows 上会碰到三件事：**装不起来、看不出环境有没有就绪、记不住教训。**

第三条最贵。Lumine2 每次启动都会 `/reset` 清空上下文，上一局学会的经验全部归零——
但它的 `thought` 字段仍然老实写出了自己错在哪。Lumine Coach 做的，就是把那句话变成下一版提示词。

---

## 问题：一个 9B 的智能体为什么"跑不动"

Lumine2 是一个开源的游戏智能体：Qwen3.5-9B，5 Hz 看画面（720p），30 Hz 出手，每步预算 200 ms。
它的记忆是双时间尺度的——最近 24 秒的画面帧，加最近 15 轮思考。

这套设计在单机游戏里够用，一上真实环境就暴露出三个层面的问题：

**① 装不起来**
官方主推 Linux / WSL2。原生 Windows 要自己解决：从 0 编译 SM120（Blackwell）内核、
从被墙的 HuggingFace 拉 18 GB 模型、以及在实测只有 22 KB/s 的官方 PyPI 上装依赖。
这不是配置问题，是一连串会让人放弃的坑。

**② 看不出环境有没有就绪**
最贵的失败不是模型笨，而是环境没准备好：

- 游戏不在前台 → 客户端是系统级键鼠，失焦 10 秒直接中止
- 显示缩放不是 100% → 点击坐标整体偏移，模型"总是点不中"
- 显存被占满 → 推理从 206 ms 掉到 600 ms，动作全部超预算

这些在日志里只留下"动作被中断"的痕迹，看不出根因。

**③ 记不住教训**
每局启动都 `POST /reset` 清空 KV。同一局内它能反思、能自我纠正；**跨局它就归零**。
上一局刚学会"M 键会打开付费商城"，下一局原样再犯。

前两条花钱能解决，第三条不行——因为这是架构决定的：**它的长期记忆不存在于权重里，只存在于提示词里。**

---

## 但有一句话留下来了

`/reset` 清得掉 KV，清不掉 JSONL。每一步日志里都有一个 `thought` 字段——模型在出手前用自然语言写下的自述。
它会老实交代自己理解错了什么：

| 日志里的 `thought` | 暴露的错误类型 |
|---|---|
| "按 M 打开世界地图" | **事实错误**——M 是付费商城，地图是 Tab |
| "点击空白处关闭提示框" | **方法错误**——该点 ✕ 或按 Esc |
| "把视角移向任务方向" | **概念错误**——俯视角没有"转视角"这回事 |
| "又遇到了刚才那名敌人" | **策略错误**——明明打不过，还走回去送死 |

这不是我们猜的，是它自己说的。**这句话是它唯一留下的经验，也是最容易转化成提示词的东西。**

---

## 闭环：从"读日志改提示词"到可自动化

人类调提示词的过程是：跑一局 → 看日志 → 想哪里不对 → 改 → 再跑。这套工具把这个循环变成闭环：

```
   跑一局                读日志              对账现实             诊断               改提示词
┌──────────┐      ┌──────────────┐    ┌──────────────┐    ┌────────────┐    ┌──────────────┐
│ Lumine2  │ ───▶ │ thought 链   │──▶ │ 进程/前台     │──▶ │ 大模型分析  │──▶ │ 只改游戏段    │
│ 客户端    │      │ 动作分布      │    │ 动作执行率     │    │ 定位根因     │    │ 契约头冻结    │
└──────────┘      │ 卡住信号      │    │ 延迟归因       │    └────────────┘    └──────┬───────┘
      ▲           └──────────────┘    └──────────────┘                              │
      └───────────────────────────────────────────────────────────────────────────┘
                              再跑一局，用趋势对比验证有没有变好
```

---

## 三个功能

| 功能 | 解决的问题 | 关键点 |
|---|---|---|
| **① Windows 一键部署** | 装不起来 | 镜像、ModelScope、uv、断点续传，一条命令 |
| **② 运行状态体检 + 日志对账** | 看不出环境对不对 | 区分"模型看错了"和"输入根本没进去" |
| **③ 提示词自进化** | 记不住教训 | 读思考链 → 安全改提示词 → 趋势验证 |

三条各自独立，也能串成一个 loop：**部署 → 体检 → 跑 → 对账 → 改 → 再跑。**

> 本仓库不包含任何特定游戏的提示词——你需要自己写一份（见文末"怎么加一个新游戏的提示词"），或者用功能③让模型帮你迭代。

---

## 边界（重要）

- **不改模型权重**，只改提示词。Coach 给的是指导，不是替它上场——这也是为什么它能在 24 GB 显存上跑。
- **只改游戏段**。契约头（输出格式、`<|action_start|>` 这类 token、合法按键名）是训练时的约定，
  动了模型可能直接崩。工具对这块做的是**结构性保护**，不是靠自觉。
- **游戏不暴露的东西不假装能验证**。死亡次数、等级流水只能以日志为准；对账报告里会明确写出"无法验证"。
- **非官方**。与 LumineResearch 无关；在线游戏自动化可能违反游戏服务条款。

## 快速开始

```powershell
git clone https://github.com/clovenhoof-lieutenant/lumine-coach.git
cd lumine-coach

# ① 一键部署（约 30~60 分钟）
cd deploy
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 `
  -Root "D:\Lumine2" -ModelDir "D:\models\Lumine2"

# ② 装进 DSH，拿到 13 个工具（可选）
cd ..\dsh-bundle
powershell -ExecutionPolicy Bypass -File .\setup.ps1
# 然后 DSH → Plugins → Add plugin → 选这个目录
```

需要单独跑某一步时，`prompt-evolve/` 下的脚本都是普通命令行工具，不依赖 DSH：

```powershell
python prompt-evolve\game_state.py "YourGame.exe"
python prompt-evolve\evolve.py digest --log <日志.jsonl>
python prompt-evolve\evolve.py trend --dir <日志目录> --count 5
```

---

## 功能①：Windows 一键部署

纯原生 Windows，**不需要 WSL2、Visual Studio、CUDA Toolkit**。

```powershell
cd deploy
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
```

### 它做了什么

1. 环境检查：64 位 Windows、NVIDIA 驱动、磁盘空间（约 30GB）
2. 安装 uv（没有的话）
3. **用 ModelScope 下载 18GB 模型**，并校验 4 个分片是否完整（防止 LFS 指针没拉下来）
4. 建服务端 venv → 装 torch 2.12.0+cu130 → 装 sash 及其余依赖 → **GPU 冒烟测试**
5. 建客户端 venv → 装客户端
6. 打印启动命令

### 参数

```powershell
.\install-windows.ps1 -Root "D:\Lumine2" -ModelDir "D:\models\Lumine2"
.\install-windows.ps1 -SkipModel            # 模型已下好
.\install-windows.ps1 -SkipServer -SkipClient
.\install-windows.ps1 -DryRun               # 只看计划，不执行
.\install-windows.ps1 -KeepGitHistory       # 保留模型目录的 .git（默认删除，省约 18GB）
.\install-windows.ps1 -PyPiMirror "https://mirrors.aliyun.com/pypi/simple"
```

### 为什么需要这个脚本（实测踩过的坑）

| 坑 | 现象 | 脚本里的处理 |
|---|---|---|
| 官方 PyPI | 大包下载只有 **22 KB/s**，卡死 | 全部走清华 TUNA 镜像（实测 **4.77 MB/s**） |
| huggingface.co | 直连超时（000），被墙 | 改用 **ModelScope** 克隆 |
| hf-mirror.com | 持续 **429** 限流 | 同上 |
| `pip install -e .` | 清华源下 build isolation 解析 setuptools 失败（`from versions: none`） | 用 **uv** 而不是 pip |
| ModelScope 克隆中断 | 留下损坏的 `.git` | 校验模型完整性；默认删除 `.git` |
| 第一次启动慢 | 编译 SM120 内核 45~70 秒 | 缓存重定向复用 `.install-cache` |

> 幂等：已经装好的步骤自动跳过，可以随时重跑中断的安装。

---

## 功能②：游戏运行状态体检

开跑前先问一句"现在能不能直接开"——因为最常见的失败不是模型笨，而是**环境没就绪**：

| 症状 | 真实原因 |
|---|---|
| 客户端跑几十步就退出 | 游戏不在前台（失焦 10 秒会自动中止） |
| 模型点按钮总是点偏 | 显示缩放不是 100%，坐标被缩放 |
| 画面糊、字太小 | 分辨率不是 1080p |
| 推理变慢、掉帧 | 显存 / GPU 被别的程序占着 |

```powershell
python game_state.py "PathOfExileSteam.exe"
```

输出示例：

```
## 游戏运行状态
- 进程 `PathOfExileSteam.exe`: 运行中（PID 20596，1648 MB）
- 窗口标题: Path of Exile 2
- 窗口客户区: 1904x993
- 前台: 是
- 所在显示器: 1920x1080（主屏），该屏 DPI 缩放 100%
- 显存: 15420 / 24455 MiB（剩余 9035 MiB）
- GPU 利用率: 41%
- 客户端 run.py: 未运行

## 体检结论
- [OK]   游戏进程在运行
- [OK]   游戏窗口在前台
- [OK]   游戏所在显示器 1920x1080
- [OK]   该显示器缩放 100%
- [WARN] 显存剩余 ≥ 15GB —— 只剩 9035 MiB；先停服务端或关掉占显存的程序
```

### 跑完以后：日志和现实对得上吗

`lm_verify` 把一局日志和当前真实游戏状态放在一起**对账**，目的是区分三类完全不同的失败：

| 对账结果 | 含义 | 该怎么办 |
|---|---|---|
| 动作 executed 率高、但行为低效 | 模型**看懂了但打不好** | 改提示词 |
| interrupted / discarded 比例高 | **输入没真正打进游戏** | 先修环境（焦点、掉帧），别改提示词 |
| 日志起始时间早于游戏进程启动 | 这是**上一局**的日志 | 重跑一局再分析 |
| 日志延迟高、但当前 GPU 很闲 | 当时是**游戏和推理抢同一张卡** | 锁游戏 FPS，不是模型慢 |

实测输出（一局 1183 步的日志）：

```
### 1. 时间线
- 日志覆盖: 2026-12-08 22:58:38 → 23:03:45（5.1 分钟，平均 0.26 秒/步）
- 游戏进程 `PathOfExileSteam.exe`: 未运行（无法核对时间线）

### 2. 动作执行
- executed 1181 / interrupted 1 / cancelled 1
- 正常执行 1181/1183（99%），异常 2 条
- [一致] 动作基本都下发了，行为统计可信

### 3. 延迟 vs 当前 GPU
- 日志延迟: avg 249ms / min 160 / max 977
- 超 200ms 预算: 1119/1182（94%）
- 当前显存: 3316 / 24455 MiB，GPU 利用率 15%
- [推断] 日志里大量超时，但当前 GPU 很闲 → 当时是游戏和推理抢同一张卡，不是模型本身慢。

### 4. 画面与动作时序
- 观测延迟 observation_age_ms: avg 19ms / max 71ms  [一致] 画面新鲜
- 动作超时 action_overrun_ms: avg 2ms / max 5ms，>50ms 计为超时：无（都在预算内）

### 5. 无法验证的部分
- 日志提到死亡 5 次、最长连续无按键 147 步、最长重复动作 91 步
- 游戏不对外暴露击杀数/死亡数/等级流水，这些只能以日志为准，无法与现实对账
```

**明确写出"无法验证"是有意的**——游戏不暴露死亡计数、等级流水，假装对上了会让诊断变成编造。

### 一个必须注意的坑：DPI 虚拟化

PowerShell / Python 进程默认 **DPI 不感知**，`GetSystemMetrics` 返回的是被缩放虚拟化后的假值：
实测在一台 4K@225% 的机器上读出了 **1707x960**，于是"分辨率是不是 1080p"直接判错。

本模块在导入时就声明 `PER_MONITOR_AWARE_V2` 拿真实像素，并用 `GetDpiForWindow` 报**游戏窗口所在那块屏**的缩放，而不是系统主屏——多显示器或虚拟显示器（远程桌面、串流）下这两者经常不同。

---

## 功能③：提示词自进化

### 为什么需要它

Lumine2 的记忆是**局内**的（约 24 秒画面 + 15 轮思考），而且**每次启动都会 `POST /reset` 清空 KV**。所以：

- 模型这一局学会了"M 键是付费商城"，**下一局就忘光**；
- 同一个错误（按错键、卡在弹窗、站着不动）会**每局重犯**。

但它有一个极强的信号源：**`thought` 字段直接说出了它理解错了什么**。

| 日志里的思考 | 暴露的错误 |
|---|---|
| "按 M 打开世界地图" | **事实错误**（M 是商城） |
| "点击空白处关闭提示框" | **方法错误**（该点 ✕ 或按 Esc） |
| "把视角移向任务方向" | **概念错误**（俯视角没有视角） |

本工具把这个信号变成可自动化的循环：

```
LM client ──JSONL──▶ digest ──▶ 大模型诊断 ──▶ patch.json ──▶ lint ──▶ apply
```

### 用法

```powershell
# 1) 分析一局日志（统计 + 思考链 + 卡住判定）
python evolve.py digest --log ..\client\execution_data\run1.jsonl

#    对比多局，看改动有没有效果
python evolve.py trend --dir ..\client\execution_data --count 5

# 给 supervisor 用：卡住时返回退出码 2
python evolve.py digest --log xxx.jsonl --stuck-exit --out digest.md

# 2) 让大模型产出最小改动（OpenAI 兼容接口）
$env:LLM_API_URL="https://api.deepseek.com/v1/chat/completions"
$env:LLM_API_KEY="sk-..."
$env:LLM_MODEL="deepseek-chat"
python evolve.py propose --log xxx.jsonl --prompt my_game_cn.txt --out patch.json

# 3) 先干跑看一眼
python evolve.py apply --prompt my_game_cn.txt --patch patch.json --dry-run

# 4) 真正写入（自动备份 .bak-时间戳）
python evolve.py apply --prompt my_game_cn.txt --patch patch.json

# 体检
python evolve.py lint --prompt my_game_cn.txt
```

### 安全设计（重要）

Lumine2 的提示词 = **契约头（训练格式）+ 游戏段（人写的内容）**，分界线是 `**当前进行的游戏**`。

| 区域 | 能否改 | 工具怎么保证 |
|---|---|---|
| 契约头（输出格式、合法按键名、按键约束） | ❌ 绝对不能 | `apply` 只在分界线之后编辑；写完还会再比对一次头部，不一致直接拒绝 |
| 游戏段 | ✅ 自由 | 新增规则插入到 `**行动原则**` 末尾；`edits` 要求原文片段唯一 |

`lint` 检查：

- **errors**（阻塞）：缺分界线、缺必备小节、体积超过上限 1.5 倍
- **warnings**（提示）：体积偏大、同一个键同时出现"必须按"和"不要按"（需人工确认，默认不阻塞，`--strict` 才阻塞）

### 卡住判定（三个信号，任一命中即告警）

| 信号 | 阈值 | 抓什么 |
|---|---|---|
| 连续无按键 | ≥ 45 步 | 站着不动、发呆 |
| **连续重复动作** | ≥ 20 步 | 撞墙、反复点同一个按钮（动作签名粗粒度：方向桶 + 按键集合） |
| **死亡循环** | 300 步内死 ≥3 次 | 打不过同一个怪还反复回去送死 |

实测命中示例：

```
run3: 连续 48 步动作重复        ← 反复点同一个提示框
run6: 连续 91 步动作重复 + 300 步内死亡 ≥3 次   ← 反复送死
```

### 验证改动是否有效

```powershell
python evolve.py trend --dir ..\client\execution_data --count 5
```

输出多局指标表 + 最旧→最新的变化。实测一次真实的改进过程：

```
无按键比例: 92% → 51%（-41%）      ← 提示词改对了
喝药次数:   0 次 → 5 次            ← "左红球=血量"那条生效
最长重复:   8 → 91 步              ← 但也暴露了新问题（卡循环）
结论: 有改善
```

### 自动监督循环

```powershell
# 跑一局 -> 判定 -> 卡住就改提示词 -> 重启
& .\client\.venv\Scripts\python.exe run.py --game my_game_cn --max-steps 300 --execution-data-path $log
py -3 evolve.py digest --log $log --stuck-exit      # 返回 2 = 卡住
if ($LASTEXITCODE -eq 2) {
    # 让大模型读 digest 给出改动，再 apply，然后重启客户端
}
```

---

## 接到 DSH 使用（可选）

工具本身是普通 CLI，任何 shell 都能调。想要更顺手的集成：把 `prompt-evolve` 包成一个 **MCP 服务器**，DSH 就会得到 11 个原生工具（部署 + 运行 + 日志 + 提示词）。

### 安装

```powershell
cd dsh-bundle
powershell -ExecutionPolicy Bypass -File .\setup.ps1   # 把 mcp_server.py 的绝对路径写进 patch
```

然后在 DSH 里安装这个目录，任选其一：

- 让 DSH 执行 `plugin_manager` 的 `install_bundle`，`target` 填 `dsh-bundle` 的绝对路径
- 或打开 **Plugins → Add plugin**，选这个目录

新开一个会话后会出现 `mcp__lumine2prompt__*` 工具：

**部署与运行**

| 工具 | 作用 |
|---|---|
| `lm_deploy_plan` | 部署预检（只读，几秒）：系统 / 驱动 / 磁盘 / uv + 6 步计划 |
| `lm_deploy` | 后台跑一键部署，立即返回 PID + 日志路径（不阻塞） |
| `lm_server_start` | 后台启动服务端，模型加载约 1~2 分钟 |
| `lm_server_stop` | 按端口整棵进程树杀掉，**释放显存** |
| `lm_server_health` | 查 `/health`，返回 status / GPU / 上下文长度 |
| `lm_game_state` | 体检游戏运行状态：进程、前台、分辨率、缩放、显存 |
| `lm_verify` | **日志 × 现实对账**：时间线、动作执行率、延迟归因、无法验证项 |
| `lm_log_tail` | 读任意日志的最后 N 行（部署日志、服务端日志） |

**日志与提示词**

| 工具 | 作用 |
|---|---|
| `lm_list_logs` | 列出目录下最近的 `*.jsonl` 执行日志 |
| `lm_digest` | 分析一局：统计、空动作比例、重复动作、死亡循环、**模型的思考链** |
| `lm_trend` | 对比多局：指标表 + 最旧→最新变化，**验证提示词改动是否有效** |
| `lm_lint` | 体检提示词（体积、必备小节、同键矛盾） |
| `lm_apply` | 安全写入改动（默认 `dry_run: true`，写盘自动备份） |

### 为什么接到 DSH 更好

`propose` 子命令需要单独配一个 LLM API key。接到 DSH 之后，**诊断由 DSH 自己的大模型来做**——它能读到 `lm_digest` 返回的思考链，也懂游戏语义，不再需要第二个模型。

而且整个安全边界不变：`lm_apply` 仍然只改游戏段，契约头碰不到。

### 典型对话

> 列出最近的日志，分析最新一局，告诉我它卡在哪、该改哪条提示词。看完先给我 dry-run 结果。

DSH 会自己串起来：`lm_list_logs` → `lm_digest` → 判断 → `lm_apply(dry_run)` → 你确认后再 `lm_apply(dry_run=false)` → 重启客户端。

---

## 怎么加一个新游戏的提示词

上游的约定：复制 `client/prompts/games/` 里任意一个已有文件，改掉这两节即可：

```
**当前进行的游戏**
<游戏名>

**当前游戏的基础按键介绍**
<键位表：哪个键干什么>
```

要点：

- **分界线以上（契约头）一个字都不要改**——那是训练时的输出格式契约，改了模型可能直接崩
- 语言跟游戏内 UI 语言一致；文件名以 `_en` 结尾会自动配对英文模式模板，其他按中文处理
- 只写"手册页"（键位 + 基础机制），不要写长篇攻略——实测规则越多，模型遵守得越少
- 写完先用 `evolve.py lint` 体检，再跑一局用 `evolve.py digest` 看哪里不对

`config.example.json` 里给了对应的 config 条目模板（`process_name` 填任务管理器里的实际 exe 名）。

---

## 实测环境

| 项目 | 值 |
|---|---|
| GPU | RTX 5090 D v2（24 GB，SM120） |
| 系统 | Windows 11，原生 Windows 部署 |
| 游戏设置 | 1920×1080，显示缩放 100% |
| 推理延迟 | 206~316 ms/步（思考步 1.0~1.4 s） |
| 显存占用 | 约 14 GB |

## 已知限制

- 模型在不确定时倾向**原地不动**（实测 50~90% 的空动作），提示词只能部分缓解
- **局内**记忆改不了（24 秒画面 / 15 轮思考），本工具只能做**跨局**学习
- 提示词有体积上限，规则堆太多会互相稀释，需要定期蒸馏
- 客户端是系统级键鼠：游戏失去焦点 10 秒会中止

## 免责声明

非官方项目，与 LumineResearch 无关。在线游戏自动化可能违反游戏服务条款，**使用风险自负**。

## 许可证

基于 [LumineResearch/Lumine2](https://github.com/LumineResearch/Lumine2)，Apache License 2.0（见 `LICENSE`）。

本仓库为独立工具集，不包含也不修改上游源代码；改动说明见 `NOTICE`。
