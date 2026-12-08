# Lumine Coach

**简体中文** | [English](README.en.md)

Lumine2 是 AGI 路上一次认真的尝试。它不调 API、不套工作流，而是让一个 9B 的模型直接看着画面、直接出手，
在真实游戏里从零学操作——"感知 → 决策 → 行动"这条端到端路线，正是通用智能体绕不开的一步。

但也正因为它是端到端跑在真实环境里的，它也提前撞上了这条路上最难的三件事。

---

## 一、它缺三样东西

**① 长期记忆几乎为零**

客户端每次启动都 `POST /reset`，服务端把 KV cache 全部丢弃。模型的上下文只有最近 **24 秒的画面 + 15 轮思考**——
严格说它的问题不是"记性差"，而是**基本没有跨局记忆**：上一局学会的，下一局从零开始。

**② 学习能力停在局内**

它会在一局里试错、调整，但这份经验没有出口：不写进权重，也不写到磁盘。同一局里的教训，出了这一局就消失。

**③ 没有联网能力**

它不知道这个游戏版本改了什么、这个 BOSS 有什么机制、这件装备值不值得捡。
人类玩家会去查 wiki，它只能盯着画面猜。游戏世界里大量知识存在于**模型权重之外**，而它没有任何通道去获取。

三条里第一条是根：**记忆断了，学习就无法累积。**

---

## 二、为什么：架构上就注定了

| 限制 | 原因 | 代价 |
|---|---|---|
| 上下文每局清空 | 24 GB 显存要撑 128K 上下文，只能按局回收 | 经验归零 |
| 记忆窗口极短 | SASH 双时间尺度：24 秒画面 + 15 轮思考 | 连"两分钟前为什么失败"都存不下 |
| 经验不进权重 | 推理时权重是只读的 | 没有任何持久化出口 |
| 无工具、无网络 | 端到端模型，不接外部工具 | 查不了 wiki、看不了更新 |

结论很硬：

> **想让它跨局变强，除了改提示词，没有第二条路**——除非重新训练模型。

---

## 三、我们的做法：把日志变成提示词

关键在于一个容易被忽略的事实：**`/reset` 清得掉 KV，清不掉磁盘上的 JSONL。**

每一步日志里都有一个 `thought` 字段——模型出手前用自然语言写下的自述。它会老实交代自己错在哪：

| 日志里的 `thought` | 暴露的错误类型 |
|---|---|
| "按 M 打开世界地图" | **事实错误**——M 是付费商城，地图是 Tab |
| "点击空白处关闭提示框" | **方法错误**——该点 ✕ 或按 Esc |
| "把视角移向任务方向" | **概念错误**——俯视角没有"转视角"这回事 |
| "又遇到了刚才那名敌人" | **策略错误**——明明打不过，还走回去送死 |

于是把 Lumine2 接上 DSH：

```
Lumine2 跑一局 ──▶ JSONL 日志 ──▶ DSH 读日志 ──▶ 对账现实 ──▶ 诊断改写 ──▶ 下一局
                                    digest        verify        apply
```

**① 读** —— 从 500 MB 的原始日志里抽出 thought 链、动作分布、卡住信号。原始日志每步带一帧图，
直接喂给模型既装不下也没法用，所以要先降噪。

**② 对账** —— 拿日志和真实游戏状态比对，避免把"环境没就绪"（没在前台、掉帧、显存被占）
误判成"模型笨"。这一步决定了该改提示词，还是该修环境。

**③ 改** —— DSH 按诊断结果改写游戏段，契约头冻结。下一局启动时生效。

---

## 四、这解决什么

**① 长期记忆：把记忆放到模型外面**

上下文只有 24 秒，这件事改不了——显存和架构决定的。但"记住"不必发生在模型里：
**提示词就是一份外置的长期记忆。** 每一条规则都是上一局踩过的坑，写进去就不会再丢。

这正是这个项目存在的理由：既然上下文小到基本啥也记不住，那就换一个地方记。

**② 学习：从"局内试错"变成"跨局累积"**

每跑一局，经验沉淀成一条规则。十局之后，提示词里装的是十局的教训，而不是十次从零开始。

**③ 联网：同一条通道顺带补上**

DSH 会联网。它查到的版本改动、BOSS 机制、装备价值，同样能通过 `apply` 写进提示词。
Lumine2 自己仍然不能搜索，但它可以**读到搜索的结果**。

---

## 五、意义

**① 不重训也能进化**
迭代成本从"几天训练"降到"几分钟改一次提示词"。9B 模型 + 持续的提示词迭代，收益是可叠加的。

**② 经验可审计**
每一条规则都能追溯到某局日志里的某句话。不是拍脑袋，不是玄学调参。

**③ 可验证**
`trend` 给出量化对比。改完是变好还是变坏，有数字，不靠感觉。

**④ 不绑定游戏**
这个循环依赖的是"结构化日志 + 可写提示词"，任何同时具备这两样的智能体都能用。游戏只是它的第一个战场。

---

## 六、边界

- **不改模型权重**，只改提示词。Coach 给的是指导，不替它上场——这也是 24 GB 显存够用的原因。
- **只改游戏段**。契约头（输出格式、`<|action_start|>` 这类 token、合法按键名）是训练时的约定，
  动了模型可能直接崩。工具对这块做的是**结构性保护**，不是靠自觉。
- **游戏不暴露的东西不假装能验证**。死亡次数、等级流水只能以日志为准；对账报告里会明确写出"无法验证"。
- **非官方**。与 LumineResearch 无关；在线游戏自动化可能违反游戏服务条款。

---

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

工具本身是普通 CLI，任何 shell 都能调。想要更顺手的集成：把 `prompt-evolve` 包成一个 **MCP 服务器**，DSH 就会得到 13 个原生工具（部署 + 运行 + 日志 + 提示词）。

### 安装

```powershell
cd dsh-bundle
powershell -ExecutionPolicy Bypass -File .\setup.ps1   # 把 mcp_server.py 的绝对路径写进 patch
```

然后在 DSH 里安装这个目录，任选其一：

- 让 DSH 执行 `plugin_manager` 的 `install_bundle`，`target` 填 `dsh-bundle` 的绝对路径
- 或打开 **Plugins → Add plugin**，选这个目录

新开一个会话后会出现 `mcp__luminecoach__*` 工具：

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
