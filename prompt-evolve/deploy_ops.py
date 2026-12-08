"""Lumine2 部署相关操作，供 MCP 工具调用。

设计取舍：
- 长任务（装模型 / 装服务端 / 起服务端）不在工具调用里同步等待，
  而是**分离进程**跑，把输出写进日志，立刻返回 PID + 日志路径，
  由调用方轮询 `tail_log`。否则 MCP 调用会阻塞几十分钟。
- 短任务（预检 / 健康检查）同步执行。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# 工具集根目录（本文件在 <toolkit>/prompt-evolve/ 下）
TOOLKIT_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = TOOLKIT_ROOT / "deploy" / "install-windows.ps1"

# Windows：无窗口启动，父进程退出后子进程继续跑。
#
# 注意：不要用 DETACHED_PROCESS(0x8) —— 实测 powershell.exe 在这种模式下会立刻退出
# 且不写任何输出。CREATE_NO_WINDOW 才是正确的选择（已实测：父进程退出后子进程存活并继续写日志）。
_NO_WINDOW = 0x08000000
_NEW_GROUP = 0x00000200


def _log_path(root: str, kind: str) -> Path:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return Path(root) / ".deploy-logs" / f"{kind}-{stamp}.log"


def _spawn(args: list[str], log_path: Path) -> int:
    """分离启动子进程，stdout/stderr 写入日志，返回 PID。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = log_path.open("a", encoding="utf-8", errors="replace")
    fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动 =====\n")
    fh.write(" ".join(args) + "\n\n")
    fh.flush()
    proc = subprocess.Popen(
        args,
        stdout=fh,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WINDOW | _NEW_GROUP,
        close_fds=True,
    )
    return proc.pid


def _check_script() -> str | None:
    if not DEPLOY_SCRIPT.is_file():
        return f"找不到部署脚本: {DEPLOY_SCRIPT}（工具集目录结构被改过？）"
    return None


def deploy_plan(root: str, model_dir: str) -> str:
    """同步跑一次 -DryRun，返回计划（约几秒）。"""
    err = _check_script()
    if err:
        return err
    if not Path(root).is_dir():
        return f"Lumine2 仓库目录不存在: {root}"
    cmd = [
        "powershell", "-ExecutionPolicy", "Bypass", "-File", str(DEPLOY_SCRIPT),
        "-Root", root, "-ModelDir", model_dir, "-DryRun",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                              encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return "预检超时（180 秒）"
    out = (proc.stdout or "") + (proc.stderr or "")
    return out.strip() or f"预检没有输出（exit {proc.returncode}）"


def deploy(root: str, model_dir: str, *, skip_model: bool = False,
           skip_server: bool = False, skip_client: bool = False,
           keep_git: bool = False) -> tuple[str, str]:
    """分离启动一键部署，返回 (消息, 日志路径)。"""
    err = _check_script()
    if err:
        return err, ""
    if not Path(root).is_dir():
        return f"Lumine2 仓库目录不存在: {root}", ""
    cmd = [
        "powershell", "-ExecutionPolicy", "Bypass", "-File", str(DEPLOY_SCRIPT),
        "-Root", root, "-ModelDir", model_dir,
    ]
    if skip_model:
        cmd.append("-SkipModel")
    if skip_server:
        cmd.append("-SkipServer")
    if skip_client:
        cmd.append("-SkipClient")
    if keep_git:
        cmd.append("-KeepGitHistory")
    log = _log_path(root, "deploy")
    pid = _spawn(cmd, log)
    msg = (
        f"部署已在后台启动（PID {pid}）。\n"
        f"日志: {log}\n"
        "用 lm_log_tail 轮询进度；完整安装通常需要 30~60 分钟（模型 18GB + torch 1.8GB）。"
    )
    return msg, str(log)


def server_start(root: str, model_path: str, port: int = 8000,
                 host: str = "127.0.0.1", idle_reset: int = 3600) -> tuple[str, str]:
    """分离启动 SASH 服务端，返回 (消息, 日志路径)。"""
    script = Path(root) / "server" / "start.ps1"
    if not script.is_file():
        return f"找不到 {script}（root 指向的是 Lumine2 仓库吗？）", ""
    if not (Path(model_path) / "config.json").is_file():
        return f"模型目录不完整（缺 config.json）: {model_path}", ""
    cmd = [
        "powershell", "-ExecutionPolicy", "Bypass", "-File", str(script),
        "-ModelPath", model_path, "-ServerHost", host, "-Port", str(port),
        "--idle-reset-secs", str(idle_reset),
    ]
    log = _log_path(root, "server")
    pid = _spawn(cmd, log)
    msg = (
        f"服务端已在后台启动（PID {pid}）。\n"
        f"日志: {log}\n"
        "模型加载 + 编译 SM120 内核约 1~2 分钟；用 lm_server_health 轮询，"
        "看到 status=ok 就绪。"
    )
    return msg, str(log)


def server_stop(port: int = 8000) -> str:
    """按端口找到监听进程，整棵进程树杀掉（释放显存）。"""
    try:
        listing = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"执行 netstat 失败: {exc}"

    pids: set[str] = set()
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "TCP" and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"):
            pids.add(parts[4])
    if not pids:
        return f"端口 {port} 没有监听进程（服务端可能已经停了）"

    lines = []
    for pid in sorted(pids):
        proc = subprocess.run(
            ["taskkill", "/PID", pid, "/T", "/F"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        lines.append(f"PID {pid}: {out or 'ok'}")
    return "已停止服务端（显存应已释放）:\n" + "\n".join(lines)


def server_health(url: str = "http://127.0.0.1:8000") -> str:
    """查 /health，返回状态摘要。"""
    endpoint = url.rstrip("/") + "/health"
    try:
        with urllib.request.urlopen(endpoint, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return f"服务端不可达（{endpoint}）：{exc}\n如果刚启动，等 1~2 分钟再试。"

    keys = ("status", "engine", "gpu", "arch_name", "kv_backend", "max_len",
            "reasoning", "reasoning_history_rounds", "action_window_frames")
    lines = [f"{endpoint}:"]
    for k in keys:
        if k in body:
            lines.append(f"- {k}: {body[k]}")
    return "\n".join(lines)


def tail_log(path: str, lines: int = 40) -> str:
    """返回日志最后 N 行。"""
    p = Path(path)
    if not p.is_file():
        return f"日志不存在: {path}"
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            data = fh.readlines()
    except OSError as exc:
        return f"读取失败: {exc}"
    tail = data[-max(1, lines):]
    head = f"（共 {len(data)} 行，显示最后 {len(tail)} 行）\n"
    return head + "".join(tail)
