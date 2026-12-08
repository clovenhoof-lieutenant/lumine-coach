"""游戏运行状态体检（Windows）。

回答一个问题：**现在这个状态，能不能直接开跑？**

检查项：
- 游戏进程是否在运行
- 游戏窗口是否在**前台**（Lumine2 客户端是系统级键鼠，失焦 10 秒会中止）
- 游戏窗口的客户区尺寸、所在显示器、该显示器的 DPI 缩放
- 系统主显示器分辨率 / 缩放
- 显存余量
- 客户端（run.py）是否在跑

注意 DPI：PowerShell/Python 进程默认是 DPI 不感知的，`GetSystemMetrics` 会返回被缩放
虚拟化后的值（例如 4K@225% 会读成 1707x960）。本模块在导入时就声明
PER_MONITOR_AWARE_V2，拿到真实像素，否则"分辨率是否 1080p"会判错。
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"

if WINDOWS:  # pragma: no cover - 仅 Windows
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    # 必须在取任何尺寸之前声明，否则拿到的是 DPI 虚拟化后的假值
    try:
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except (AttributeError, OSError):
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            try:
                _user32.SetProcessDPIAware()
            except (AttributeError, OSError):
                pass

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM,
    )
    _MONITOR_DEFAULTTONEAREST = 2
    _MONITORINFOF_PRIMARY = 0x1


# --------------------------------------------------------------------------- 查询
def _tasklist(image: str) -> list[dict]:
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith('"'):
            continue
        cells = [c.strip('"') for c in line.split('","')]
        if len(cells) < 5 or not cells[1].isdigit():
            continue
        mem = cells[4].replace(",", "").replace("K", "").strip()
        rows.append({
            "image": cells[0],
            "pid": int(cells[1]),
            "mem_mb": int(mem) / 1024 if mem.isdigit() else 0.0,
        })
    return rows


def _find_window(pid: int) -> dict | None:
    found: dict = {}

    def callback(hwnd, _lparam):
        wpid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value != pid or not _user32.IsWindowVisible(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        rect = wintypes.RECT()
        _user32.GetClientRect(hwnd, ctypes.byref(rect))
        found.update({
            "hwnd": hwnd,
            "title": buf.value,
            "client_w": rect.right - rect.left,
            "client_h": rect.bottom - rect.top,
        })
        return False

    _user32.EnumWindows(_WNDENUMPROC(callback), 0)
    return found or None


def _monitors() -> list[dict]:
    out: list[dict] = []

    def callback(hmon, _hdc, _rect, _lparam):
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            out.append({
                "hmon": hmon,
                "x": r.left, "y": r.top,
                "w": r.right - r.left, "h": r.bottom - r.top,
                "primary": bool(info.dwFlags & _MONITORINFOF_PRIMARY),
            })
        return True

    _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(callback), 0)
    return out


def _dpi_of_window(hwnd) -> int:
    try:
        return int(_user32.GetDpiForWindow(hwnd))
    except (AttributeError, OSError):
        try:
            return int(_user32.GetDpiForSystem())
        except (AttributeError, OSError):
            return 96


def _monitor_of_window(hwnd) -> dict | None:
    hmon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    for mon in _monitors():
        if mon["hmon"] == hmon:
            return mon
    return None


def _gpu_info() -> dict | None:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (proc.stdout or "").strip().splitlines()
    if not lines:
        return None
    parts = [p.strip() for p in lines[0].split(",")]
    if len(parts) < 3:
        return None
    try:
        return {"used": int(parts[0]), "total": int(parts[1]), "util": int(parts[2])}
    except ValueError:
        return None


def _client_running() -> int:
    """用 PowerShell 查有没有 python 进程在跑 client 的 run.py。"""
    script = (
        "(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" "
        "| Where-Object { $_.CommandLine -like '*run.py*' }).Count"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
        )
        text = (proc.stdout or "").strip()
        return int(text) if text.isdigit() else 0
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 0


def _resolve_process_name(process_name: str, config_path: str, game: str) -> str:
    if process_name:
        return process_name
    if config_path and game and Path(config_path).is_file():
        try:
            cfg = json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
            return (cfg.get("games", {}).get(game, {}) or {}).get("process_name", "") or ""
        except (OSError, json.JSONDecodeError):
            return ""
    return ""


# --------------------------------------------------------------------------- 主函数
def game_state(process_name: str = "", config_path: str = "", game: str = "") -> str:
    if not WINDOWS:
        return "这个检查只支持 Windows。"

    name = _resolve_process_name(process_name, config_path, game)
    if not name:
        return ("不知道游戏进程名。请传 process_name（如 PathOfExileSteam.exe），"
                "或传 config_path + game 让我从 client/config.json 读。")

    lines: list[str] = ["## 游戏运行状态", ""]
    checks: list[tuple[str, bool, str]] = []

    foreground = _user32.GetForegroundWindow()
    procs = _tasklist(name)
    window = None

    # —— 进程与窗口 ——
    if procs:
        pid = procs[0]["pid"]
        lines.append(f"- 进程 `{name}`: **运行中**（PID {pid}，{procs[0]['mem_mb']:.0f} MB）")
        checks.append(("游戏进程在运行", True, ""))
        window = _find_window(pid)
    else:
        lines.append(f"- 进程 `{name}`: **未运行**")
        checks.append(("游戏进程在运行", False, "先启动游戏"))

    if window:
        is_fg = window["hwnd"] == foreground
        dpi = _dpi_of_window(window["hwnd"])
        mon = _monitor_of_window(window["hwnd"])
        lines.append(f"- 窗口标题: {window['title']}")
        lines.append(f"- 窗口客户区: {window['client_w']}x{window['client_h']}")
        lines.append(f"- 前台: **{'是' if is_fg else '否'}**"
                     + ("" if is_fg else "  ← 必须切回游戏，否则客户端 10 秒后自动中止"))
        if mon:
            lines.append(f"- 所在显示器: {mon['w']}x{mon['h']}"
                         + ("（主屏）" if mon["primary"] else "")
                         + f"，该屏 DPI 缩放 {round(dpi / 96 * 100)}%")
        checks.append(("游戏窗口在前台", is_fg, "切回游戏窗口" if not is_fg else ""))
        # 客户端实际的抓取源是游戏窗口所在的显示器
        if mon:
            ok = mon["w"] == 1920 and mon["h"] == 1080
            checks.append((f"游戏所在显示器 1920x1080", ok,
                           "" if ok else f"当前 {mon['w']}x{mon['h']}；全屏 1080p 时可能已切换，以窗口客户区为准"))
        scale_ok = round(dpi / 96 * 100) == 100
        checks.append(("该显示器缩放 100%", scale_ok,
                       "" if scale_ok else f"当前 {round(dpi / 96 * 100)}%，不改会让点击坐标偏移"))
    elif procs:
        lines.append("- 窗口: 没找到可见窗口（可能还在加载，或被最小化）")
        checks.append(("游戏窗口在前台", False, "等加载完成或还原窗口"))

    # —— 显示器总览 ——
    mons = _monitors()
    lines.append("")
    lines.append(f"- 显示器数量: {len(mons)}")
    for i, mon in enumerate(mons, 1):
        tag = "主屏" if mon["primary"] else "扩展"
        lines.append(f"  - #{i} {tag}: {mon['w']}x{mon['h']} @ ({mon['x']},{mon['y']})")

    # —— GPU ——
    gpu = _gpu_info()
    lines.append("")
    if gpu:
        free = gpu["total"] - gpu["used"]
        lines.append(f"- 显存: {gpu['used']} / {gpu['total']} MiB（剩余 {free} MiB）")
        lines.append(f"- GPU 利用率: {gpu['util']}%")
        checks.append(("显存剩余 ≥ 15GB", free >= 15 * 1024,
                       "" if free >= 15 * 1024 else f"只剩 {free} MiB；先 lm_server_stop 或关掉占显存的程序"))
    else:
        lines.append("- GPU: 读不到（nvidia-smi 不可用）")

    # —— 客户端 ——
    clients = _client_running()
    lines.append("")
    if clients:
        lines.append(f"- 客户端 run.py: **{clients} 个在跑**")
    else:
        lines.append("- 客户端 run.py: 未运行")

    # —— 结论 ——
    lines.append("")
    lines.append("## 体检结论")
    for label, ok, hint in checks:
        lines.append(f"- {'[OK]  ' if ok else '[WARN]'} {label}" + (f" —— {hint}" if hint else ""))

    failed = [c for c in checks if not c[1]]
    lines.append("")
    if failed:
        lines.append(f"**先修 {len(failed)} 项再开跑**；桌面缩放/多显示器这类项如果游戏是全屏 1080p 可能实际没问题，"
                     "以游戏窗口客户区（应约 1920x1080 或 1904x993）为准。")
    else:
        lines.append("**可以直接开跑**（跑之前手动关掉游戏里的所有菜单/面板）。")
    return "\n".join(lines)


# --------------------------------------------------------------------------- 日志 × 现实 交叉验证
def _ps(script: str, timeout: int = 25) -> str:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return (proc.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _process_start_iso(image: str) -> str:
    """取进程启动时间（ISO8601 本地时区）。"""
    script = (
        f"$p = Get-CimInstance Win32_Process -Filter \"Name='{image}'\" | Select-Object -First 1; "
        "if ($p) { $p.CreationDate.ToString('o') }"
    )
    return _ps(script)


def _stats(values: list[float]) -> tuple[float, float, float]:
    if not values:
        return 0.0, 0.0, 0.0
    return sum(values) / len(values), min(values), max(values)


def verify(log_path: str = "", process_name: str = "", config_path: str = "",
           game: str = "") -> str:
    """把一局日志和当前真实游戏状态放在一起对账。"""
    if not WINDOWS:
        return "这个检查只支持 Windows。"
    if not log_path or not Path(log_path).is_file():
        return f"日志不存在: {log_path}"

    # 延迟导入，避免和 evolve 形成循环依赖时的启动开销
    from evolve import load_jsonl  # noqa: PLC0415

    records = load_jsonl(Path(log_path))
    if not records:
        return f"日志为空或无法解析: {log_path}"

    from collections import Counter
    from datetime import datetime, timezone

    statuses = Counter(str(r.get("action_status") or "(空)") for r in records)
    lat = [float(r["inference_latency_ms"]) for r in records
           if isinstance(r.get("inference_latency_ms"), (int, float))]
    over = [float(r["action_overrun_ms"]) for r in records
            if isinstance(r.get("action_overrun_ms"), (int, float))]
    age = [float(r["observation_age_ms"]) for r in records
           if isinstance(r.get("observation_age_ms"), (int, float))]
    starts = [float(r["request_started_at_unix"]) for r in records
              if isinstance(r.get("request_started_at_unix"), (int, float))]

    total = len(records)
    out = ["## 日志 × 现实 对账", "", f"日志: `{Path(log_path).name}`（{total} 步）", ""]

    # —— 1. 时间线：这局日志和现在这个游戏进程是同一局吗 ——
    out.append("### 1. 时间线")
    log_start_dt = None
    if starts:
        span = max(starts) - min(starts)
        log_start_dt = datetime.fromtimestamp(min(starts), tz=timezone.utc).astimezone()
        log_end_dt = datetime.fromtimestamp(max(starts), tz=timezone.utc).astimezone()
        out.append(f"- 日志覆盖: {log_start_dt:%Y-%m-%d %H:%M:%S} → {log_end_dt:%H:%M:%S}"
                   f"（{span / 60:.1f} 分钟，平均 {span / max(total, 1):.2f} 秒/步）")
    else:
        out.append("- 日志里没有时间戳字段")

    name = _resolve_process_name(process_name, config_path, game)
    if name:
        iso = _process_start_iso(name)
        if iso:
            try:
                proc_start = datetime.fromisoformat(iso)
                out.append(f"- 游戏进程启动: {proc_start:%Y-%m-%d %H:%M:%S}")
                if log_start_dt:
                    if log_start_dt >= proc_start:
                        out.append("- [一致] 日志发生在游戏启动之后 → 大概率同一局")
                    else:
                        out.append("- [矛盾] 日志早于游戏启动 → **这是上一局的日志**，游戏可能重启过")
            except ValueError:
                out.append(f"- 游戏进程启动: {iso}")
        else:
            out.append(f"- 游戏进程 `{name}`: 未运行（无法核对时间线）")

    # —— 2. 动作是否真的下发 ——
    out.append("")
    out.append("### 2. 动作执行")
    executed = statuses.get("executed", 0)
    broken = total - executed
    out.append("- " + " / ".join(f"{k} {v}" for k, v in statuses.most_common()))
    if total:
        out.append(f"- 正常执行 {executed}/{total}（{executed * 100 // total}%），异常 {broken} 条")
        if broken * 100 // total > 20:
            out.append("- [矛盾] 异常比例 >20%：日志里的动作有相当一部分**没真正打到游戏**，"
                       "多半是游戏失焦、卡帧，或客户端被中断。这种局的行为统计不可信。")
        else:
            out.append("- [一致] 动作基本都下发了，行为统计可信")

    # —— 3. 延迟 vs 当前 GPU ——
    out.append("")
    out.append("### 3. 延迟 vs 当前 GPU")
    if lat:
        avg, lo, hi = _stats(lat)
        slow = sum(1 for v in lat if v > 200)
        out.append(f"- 日志延迟: avg {avg:.0f}ms / min {lo:.0f} / max {hi:.0f}")
        out.append(f"- 超 200ms 预算: {slow}/{len(lat)}（{slow * 100 // len(lat)}%）")
    gpu = _gpu_info()
    if gpu:
        out.append(f"- 当前显存: {gpu['used']} / {gpu['total']} MiB，GPU 利用率 {gpu['util']}%")
        if lat and slow * 100 // len(lat) > 30 and gpu["util"] < 30:
            out.append("- [推断] 日志里大量超时，但当前 GPU 很闲 → 当时是**游戏和推理抢同一张卡**，"
                       "不是模型本身慢。下次把游戏 FPS 锁 60 再试。")
        elif lat and slow * 100 // len(lat) > 30 and gpu["util"] >= 70:
            out.append("- [推断] 现在 GPU 也很忙 → 先腾出显存/算力，再判断延迟。")
    else:
        out.append("- GPU: 读不到")

    # —— 4. 画面新鲜度与动作超时 ——
    out.append("")
    out.append("### 4. 画面与动作时序")
    if age:
        a_avg, a_lo, a_hi = _stats(age)
        out.append(f"- 观测延迟 observation_age_ms: avg {a_avg:.0f}ms / max {a_hi:.0f}ms"
                   + ("  [警告] 超过 200ms，画面是陈旧的" if a_hi > 200 else "  [一致] 画面新鲜"))
    else:
        out.append("- 没有 observation_age_ms 字段")
    if over:
        o_avg, _o_lo, o_hi = _stats(over)
        # 几毫秒是调度抖动，50ms 以上才算动作真的拖了
        late = sum(1 for v in over if v > 50)
        verdict = "无（都在预算内）" if late == 0 else f"{late}/{len(over)} 条明显超时"
        out.append(f"- 动作超时 action_overrun_ms: avg {o_avg:.0f}ms / max {o_hi:.0f}ms，"
                   f">50ms 计为超时：{verdict}")

    # —— 5. 无法验证的部分 ——
    from evolve import digest  # noqa: PLC0415
    d = digest(records)
    out.append("")
    out.append("### 5. 无法验证的部分")
    out.append(f"- 日志提到死亡 {d['deaths_in_thoughts']} 次、最长连续无按键 {d['longest_idle_streak']} 步、"
               f"最长重复动作 {d['longest_repeat_streak']} 步")
    out.append("- 游戏不对外暴露击杀数/死亡数/等级流水，这些**只能以日志为准**，无法与现实对账")

    out.append("")
    out.append("### 小结")
    out.append("- 时间线和动作执行率一致 → 日志可信，可以据此改提示词")
    out.append("- 时间线矛盾或异常比例高 → 先解决环境（前台/失焦/掉帧），别急着改提示词")
    return "\n".join(out)
