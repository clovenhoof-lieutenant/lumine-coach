#!/usr/bin/env python3
"""Lumine2 提示词工具的 MCP 服务器（stdio 传输，纯标准库，零依赖）。

把 prompt-evolve 的能力暴露成 MCP 工具，让 DSH（或任何 MCP 客户端）里的
大模型智能体直接调用：读日志 -> 自己诊断 -> 安全改提示词。

设计要点：
- 不调用外部 LLM。诊断交给调用方的智能体（这正是价值所在：它比脚本更懂语义）。
- 所有写操作默认 dry_run=True；只有显式 dry_run=False 才落盘，且自动备份。
- 契约头（训练格式）结构性保护：编辑只作用于 `**当前进行的游戏**` 之后。

用法：
  python mcp_server.py            # 由 MCP 客户端以子进程方式启动
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from evolve import (  # noqa: E402
    CONTRACT_MARKER,
    digest,
    format_digest,
    apply_patch,
    lint,
    load_jsonl,
    split_boundary,
    trend,
)
import deploy_ops  # noqa: E402
import game_state as game_state_mod  # noqa: E402

SERVER_INFO = {"name": "lumine-coach", "version": "1.2.0"}
DEFAULT_PROTOCOL = "2024-11-05"


# --------------------------------------------------------------------------- 工具实现
def tool_digest(args: dict) -> tuple[str, bool]:
    log_path = args.get("log_path", "")
    if not log_path:
        return "缺少参数 log_path", True
    path = Path(log_path)
    if not path.is_file():
        return f"日志不存在: {log_path}", True
    records = load_jsonl(path)
    if not records:
        return f"日志为空或无法解析: {log_path}", True
    d = digest(records)
    text = format_digest(d, int(args.get("max_thoughts", 20)))
    if d["stuck"]:
        text += "\n\n## 卡住判定\n- **卡住，建议立即介入**：" + "；".join(d["stuck_reasons"])
    else:
        text += "\n\n## 卡住判定\n- 正常"
    return text, False


def tool_trend(args: dict) -> tuple[str, bool]:
    paths = [Path(p) for p in (args.get("log_paths") or [])]
    if not paths and args.get("dir_path"):
        root = Path(args["dir_path"])
        if not root.is_dir():
            return f"目录不存在: {args['dir_path']}", True
        found = sorted(root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        found = [p for p in found if not p.name.endswith(".server.jsonl")]
        paths = found[-int(args.get("count", 5)):]
    if not paths:
        return "需要 log_paths，或提供 dir_path 让我自动扫描", True
    return trend(paths), False


def tool_lint(args: dict) -> tuple[str, bool]:
    prompt_path = args.get("prompt_path", "")
    if not prompt_path:
        return "缺少参数 prompt_path", True
    path = Path(prompt_path)
    if not path.is_file():
        return f"提示词不存在: {prompt_path}", True
    text = path.read_text(encoding="utf-8-sig")
    try:
        header, body = split_boundary(text)
    except ValueError as exc:
        return str(exc), True
    errors, warnings = lint(text)
    size_kb = len(text.encode("utf-8")) / 1024
    lines = [
        f"契约头 {len(header.splitlines())} 行 | 游戏段 {len(body.splitlines())} 行 | {size_kb:.1f}KB",
        "",
    ]
    lines += [f"[ERROR] {e}" for e in errors]
    lines += [f"[WARN] {w}" for w in warnings]
    if not errors and not warnings:
        lines.append("OK: 没有发现问题")
    return "\n".join(lines), bool(errors)


def tool_apply(args: dict) -> tuple[str, bool]:
    prompt_path = args.get("prompt_path", "")
    if not prompt_path:
        return "缺少参数 prompt_path", True
    path = Path(prompt_path)
    if not path.is_file():
        return f"提示词不存在: {prompt_path}", True

    dry_run = bool(args.get("dry_run", True))
    additions = args.get("additions") or []
    edits = args.get("edits") or []
    if not additions and not edits:
        return "additions 和 edits 都为空，没有改动可应用", True

    original = path.read_text(encoding="utf-8-sig")
    patch = {"additions": additions, "edits": edits}
    try:
        updated, changes = apply_patch(original, patch)
    except ValueError as exc:
        return f"应用失败: {exc}", True

    header_before, _ = split_boundary(original)
    header_after, _ = split_boundary(updated)
    if header_before != header_after:
        return "拒绝写入：契约头被改动（这是训练格式，不能改）", True

    errors, warnings = lint(updated)
    report = [f"{'[dry-run] ' if dry_run else ''}变更:"]
    report += [f"  {c}" for c in changes]
    if warnings:
        report.append("告警:")
        report += [f"  [WARN] {w}" for w in warnings]
    if errors:
        report.append("错误:")
        report += [f"  [ERROR] {e}" for e in errors]
        return "\n".join(report) + "\n存在错误，未写入。", True

    if dry_run:
        return "\n".join(report) + "\n未写入（dry_run=true）。确认后用 dry_run=false 再调用一次。", False

    import shutil
    import time
    backup = path.with_suffix(path.suffix + f".bak-{time.strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(path, backup)
    path.write_text(updated, encoding="utf-8")
    return "\n".join(report) + f"\n已写入 {path}（备份 {backup.name}）。记得重启 Lumine2 客户端让提示词生效。", False


def tool_list_logs(args: dict) -> tuple[str, bool]:
    dir_path = args.get("dir_path", "")
    if not dir_path:
        return "缺少参数 dir_path", True
    root = Path(dir_path)
    if not root.is_dir():
        return f"目录不存在: {dir_path}", True
    files = sorted(root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return f"{dir_path} 下没有 .jsonl 日志", False
    lines = ["最近的日志（按修改时间倒序）:"]
    for p in files[:20]:
        size_mb = p.stat().st_size / 1024 / 1024
        lines.append(f"- {p.name}  {size_mb:.1f}MB")
    return "\n".join(lines), False


TOOLS = {
    "lm_deploy_plan": {
        "fn": lambda a: (deploy_ops.deploy_plan(a.get("root", ""), a.get("model_dir", "")), False),
        "description": (
            "部署预检（只读，几秒）：检查 64 位 Windows、NVIDIA 驱动、磁盘空间、uv，"
            "并列出将执行的 6 个步骤。不安装任何东西。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Lumine2 仓库根目录（含 client/ server/）"},
                "model_dir": {"type": "string", "description": "模型存放目录，如 C:/models/Lumine2"},
            },
            "required": ["root", "model_dir"],
        },
    },
    "lm_deploy": {
        "fn": lambda a: (deploy_ops.deploy(
            a.get("root", ""), a.get("model_dir", ""),
            skip_model=bool(a.get("skip_model")), skip_server=bool(a.get("skip_server")),
            skip_client=bool(a.get("skip_client")), keep_git=bool(a.get("keep_git")),
        )[0], False),
        "description": (
            "一键部署（后台分离运行）：装 uv -> ModelScope 下模型 -> 装服务端(torch cu130 + SM120 内核)"
            " -> GPU 冒烟 -> 装客户端。立即返回 PID 和日志路径，用 lm_log_tail 轮询。"
            "全量约 30~60 分钟。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Lumine2 仓库根目录"},
                "model_dir": {"type": "string", "description": "模型存放目录"},
                "skip_model": {"type": "boolean", "description": "跳过模型下载（已下好的话）"},
                "skip_server": {"type": "boolean"},
                "skip_client": {"type": "boolean"},
                "keep_git": {"type": "boolean", "description": "保留模型目录的 .git（默认删除省 18GB）"},
            },
            "required": ["root", "model_dir"],
        },
    },
    "lm_log_tail": {
        "fn": lambda a: (deploy_ops.tail_log(a.get("path", ""), int(a.get("lines", 40))), False),
        "description": "读取任意日志文件的最后 N 行（部署日志、服务端日志都能看）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "日志文件的绝对路径"},
                "lines": {"type": "integer", "description": "最后多少行，默认 40"},
            },
            "required": ["path"],
        },
    },
    "lm_server_start": {
        "fn": lambda a: (deploy_ops.server_start(
            a.get("root", ""), a.get("model_path", ""),
            int(a.get("port", 8000)), a.get("host", "127.0.0.1"),
            int(a.get("idle_reset", 3600)),
        )[0], False),
        "description": (
            "后台启动 SASH 服务端（分离进程，不阻塞）。返回 PID 和日志路径；"
            "模型加载约 1~2 分钟，用 lm_server_health 轮询就绪。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Lumine2 仓库根目录"},
                "model_path": {"type": "string", "description": "模型目录（含 config.json）"},
                "port": {"type": "integer", "description": "端口，默认 8000"},
                "host": {"type": "string", "description": "监听地址，默认 127.0.0.1"},
                "idle_reset": {"type": "integer", "description": "空闲多少秒清空上下文，默认 3600"},
            },
            "required": ["root", "model_path"],
        },
    },
    "lm_server_health": {
        "fn": lambda a: (deploy_ops.server_health(a.get("url", "http://127.0.0.1:8000")), False),
        "description": "查询服务端 /health，返回 status、GPU、上下文长度等关键字段。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "服务根地址，默认 http://127.0.0.1:8000"},
            },
        },
    },
    "lm_verify": {
        "fn": lambda a: (game_state_mod.verify(
            a.get("log_path", ""), a.get("process_name", ""),
            a.get("config_path", ""), a.get("game", "")), False),
        "description": (
            "把一局日志和当前真实游戏状态放在一起对账："
            "① 时间线（日志是否属于现在这个游戏进程）"
            "② 动作执行率（executed/interrupted/discarded，判断输入是否真的打进了游戏）"
            "③ 日志延迟 vs 当前 GPU（判断超时是模型慢还是游戏抢卡）"
            "④ 画面新鲜度 / 动作超时"
            "⑤ 明确列出无法验证的部分。用于区分「模型看错了」和「输入根本没进去」。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "log_path": {"type": "string", "description": "一局执行日志的绝对路径"},
                "process_name": {"type": "string", "description": "游戏 exe 名"},
                "config_path": {"type": "string", "description": "client/config.json 路径（可代替 process_name）"},
                "game": {"type": "string", "description": "config 里的游戏键名"},
            },
            "required": ["log_path"],
        },
    },
    "lm_game_state": {
        "fn": lambda a: (game_state_mod.game_state(
            a.get("process_name", ""), a.get("config_path", ""), a.get("game", "")), False),
        "description": (
            "体检游戏运行状态：进程是否在跑、窗口是否在前台（失焦 10 秒客户端会中止）、"
            "客户区尺寸、屏幕分辨率、DPI 缩放（官方要求 1080p + 100%）、显存余量，"
            "并给出「能不能直接开跑」的结论。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "process_name": {"type": "string", "description": "游戏 exe 名，如 PathOfExileSteam.exe"},
                "config_path": {"type": "string", "description": "client/config.json 的路径（可代替 process_name）"},
                "game": {"type": "string", "description": "config.json 里的游戏键名，配合 config_path 使用"},
            },
        },
    },
    "lm_server_stop": {
        "fn": lambda a: (deploy_ops.server_stop(int(a.get("port", 8000))), False),
        "description": (
            "按端口找到服务端监听进程并整棵进程树杀掉，释放显存。"
            "客户端停止不等于服务端停止——需要显存时调这个。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "port": {"type": "integer", "description": "服务端端口，默认 8000"},
            },
        },
    },
    "lm_digest": {
        "fn": tool_digest,
        "description": (
            "分析一局 Lumine2 执行日志（JSONL），返回：步数统计、空动作比例、"
            "最长连续无按键 / 连续重复动作 / 死亡循环（三类卡住信号）、"
            "以及模型的思考链（thought）。思考链会直接暴露模型理解错了什么。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "log_path": {"type": "string", "description": "日志 JSONL 的绝对路径"},
                "max_thoughts": {"type": "integer", "description": "最多返回多少条思考，默认 20"},
            },
            "required": ["log_path"],
        },
    },
    "lm_trend": {
        "fn": tool_trend,
        "description": (
            "对比多局日志，输出指标表（步数 / 无按键% / 点击 / 喝药 / 最长无按键 / "
            "最长重复动作 / 死亡 / 卡住 / 延迟），并给出最旧到最新的变化和结论。"
            "用来验证改完提示词到底有没有变好。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dir_path": {"type": "string", "description": "日志目录（自动取最近 count 局）"},
                "log_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "直接指定日志文件，按时间顺序（最旧在前）",
                },
                "count": {"type": "integer", "description": "从 dir_path 取最近几局，默认 5"},
            },
        },
    },
    "lm_lint": {
        "fn": tool_lint,
        "description": (
            "检查一份 Lumine2 游戏提示词：契约头/游戏段行数、体积、"
            "必备小节是否缺失、同一个按键是否同时出现「必须按」和「不要按」。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt_path": {"type": "string", "description": "提示词 .txt 的绝对路径"},
            },
            "required": ["prompt_path"],
        },
    },
    "lm_apply": {
        "fn": tool_apply,
        "description": (
            "把提示词改动安全地写入文件。只能修改 `%s` 之后的内容；"
            "契约头被改动会被拒绝。默认 dry_run=true（只预览不落盘），"
            "确认后再用 dry_run=false 落盘（自动备份）。"
        ) % CONTRACT_MARKER,
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt_path": {"type": "string", "description": "提示词 .txt 的绝对路径"},
                "additions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要新增的规则（自动插到「行动原则」小节末尾）",
                },
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old": {"type": "string"},
                            "new": {"type": "string"},
                        },
                        "required": ["old", "new"],
                    },
                    "description": "替换改动；old 必须在游戏段里唯一出现",
                },
                "dry_run": {"type": "boolean", "description": "true=只预览，默认 true"},
            },
            "required": ["prompt_path"],
        },
    },
    "lm_list_logs": {
        "fn": tool_list_logs,
        "description": "列出一个目录下最近的 Lumine2 执行日志（.jsonl），用于找到要分析的日志。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dir_path": {"type": "string", "description": "日志目录，通常是 client/execution_data"},
            },
            "required": ["dir_path"],
        },
    },
}


# --------------------------------------------------------------------------- MCP 协议
def reply(msg_id, result=None, error=None) -> None:
    payload = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg: dict) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        reply(msg_id, {
            "protocolVersion": params.get("protocolVersion", DEFAULT_PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    elif method == "notifications/initialized":
        return  # 通知，不回
    elif method == "ping":
        reply(msg_id, {})
    elif method == "tools/list":
        reply(msg_id, {
            "tools": [
                {"name": name, "description": spec["description"], "inputSchema": spec["inputSchema"]}
                for name, spec in TOOLS.items()
            ]
        })
    elif method == "tools/call":
        name = params.get("name")
        spec = TOOLS.get(name)
        if not spec:
            reply(msg_id, error={"code": -32602, "message": f"未知工具: {name}"})
            return
        try:
            text, is_error = spec["fn"](params.get("arguments") or {})
        except Exception as exc:  # 工具内部异常不崩服务器
            reply(msg_id, {"content": [{"type": "text", "text": f"工具执行异常: {exc}"}], "isError": True})
            return
        reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    else:
        if msg_id is not None:
            reply(msg_id, error={"code": -32601, "message": f"不支持的方法: {method}"})


def main() -> int:
    sys.stderr.write(f"[lumine-coach] MCP server ready: {SERVER_INFO['name']} v{SERVER_INFO['version']}\n")
    sys.stderr.flush()
    for line in sys.stdin:
        line = line.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            sys.stderr.write(f"[lumine2-prompt] 无法解析的输入: {line[:200]}\n")
            continue
        try:
            handle(msg)
        except Exception as exc:
            sys.stderr.write(f"[lumine2-prompt] 处理失败: {exc}\n")
            if isinstance(msg, dict) and msg.get("id") is not None:
                reply(msg["id"], error={"code": -32603, "message": str(exc)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
