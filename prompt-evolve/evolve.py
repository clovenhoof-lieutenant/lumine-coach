#!/usr/bin/env python3
"""Lumine2 提示词自进化工具 / Prompt evolution toolkit for Lumine2.

解决的核心问题：Lumine2 每局开始都会 /reset，模型记不住上一局的教训；
而每局日志（JSONL）里，模型的 **thought 直接说出了它理解错了什么**。
本工具把「读日志 -> 诊断 -> 改提示词」这个人工循环自动化。

子命令：
  digest   分析一局日志，输出统计 + 思考链 + 卡住判定
  propose  把摘要发给大模型，产出最小改动建议（JSON）
  apply    安全地把改动写进提示词（校验边界 + lint + 备份）
  lint     检查提示词：契约头是否被改、体积、同键矛盾

设计约束（来自项目结构）：
  * 提示词 = 契约头（训练格式，**绝不能改**）+ 游戏段（可以改）
  * 分界线是 `**当前进行的游戏**`
  * 只允许在分界线之后增删

用法：
  python evolve.py digest  --log ..\\client\\execution_data\\run1.jsonl
  python evolve.py propose --log ... --prompt ..\\client\\prompts\\games\\my_game_cn.txt
  python evolve.py apply   --prompt ... --patch patch.json
  python evolve.py lint    --prompt ...
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path

# 契约头与游戏段的分界线：这一行之前的内容属于训练契约，禁止修改
CONTRACT_MARKER = "**当前进行的游戏**"
# 提示词体积上限（KB）。超过后模型注意力会明显稀释。
MAX_PROMPT_KB = 24.0
# 连续多少步没有任何按键就判定为"卡住"
STUCK_STREAK = 45
# 连续多少步动作签名完全相同就判定为"原地重复"（撞墙、反复点同一处）
REPEAT_STREAK = 20
# 多少次死亡发生在多少步之内算"死亡循环"
DEATH_LOOP_COUNT = 3
DEATH_LOOP_WINDOW = 300


# --------------------------------------------------------------------------- 日志解析
def load_jsonl(path: Path) -> list[dict]:
    records = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


_KEY_RE = re.compile(r"^[A-Za-z0-9]{1,12}$")


def step_action(action) -> tuple[bool, list[str]]:
    """返回 (是否有鼠标位移, 按键列表)。"""
    mouse_moved = False
    keys: list[str] = []
    if not action:
        return mouse_moved, keys
    for item in action:
        try:
            value = item["value"] if isinstance(item, dict) else item
            dx, dy, wheel = value[0]
            if dx or dy or wheel:
                mouse_moved = True
            for k in value[1] or []:
                if isinstance(k, str) and _KEY_RE.match(k):
                    keys.append(k)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return mouse_moved, keys


def _first_slice(action) -> tuple[tuple[int, int, int], list[str]]:
    """取第一步时间片的 (dx, dy, wheel) 与按键，用于动作签名。"""
    if not action:
        return (0, 0, 0), []
    try:
        value = action[0]["value"] if isinstance(action[0], dict) else action[0]
        dx, dy, wheel = value[0]
        keys = [k for k in (value[1] or []) if isinstance(k, str)]
        return (dx, dy, wheel), keys
    except (KeyError, IndexError, TypeError, ValueError):
        return (0, 0, 0), []


def action_signature(action) -> str:
    """把一步动作压成粗粒度签名：方向桶 + 按键集合。

    用粗粒度是为了让"一直按住 W 撞墙""反复点同一处"这类循环能被识别，
    而鼠标微小的数值抖动不会把它打散。
    """
    (_dx, _dy, _wheel), keys = _first_slice(action)
    dx, dy = _dx, _dy

    def bucket(v: int) -> int:
        if abs(v) < 3:
            return 0
        return 1 if v > 0 else -1

    return f"{bucket(dx)},{bucket(dy)}|{','.join(sorted(k.upper() for k in keys))}"


def digest(records: list[dict]) -> dict:
    total = len(records)
    no_key = click = potion = pure_idle = 0
    latencies: list[float] = []
    thoughts: list[dict] = []
    deaths = 0
    death_steps: list[int] = []
    longest_idle = 0
    cur_idle = 0
    longest_repeat = 0
    cur_sig = None
    cur_repeat = 0

    for r in records:
        action = r.get("action_string")
        mouse, keys = step_action(action)
        lowered = [k.lower() for k in keys]
        if not keys:
            no_key += 1
            cur_idle += 1
            longest_idle = max(longest_idle, cur_idle)
        else:
            cur_idle = 0
        if any(k in ("lmb", "rmb", "mmb") for k in lowered):
            click += 1
        if any(k in ("1", "2", "one", "two") for k in lowered):
            potion += 1
        if not keys and not mouse:
            pure_idle += 1

        # 重复动作：撞墙按 W、反复点同一处都会命中
        sig = action_signature(action)
        if sig == cur_sig:
            cur_repeat += 1
        else:
            cur_sig = sig
            cur_repeat = 1
        longest_repeat = max(longest_repeat, cur_repeat)

        lat = r.get("inference_latency_ms")
        if isinstance(lat, (int, float)):
            latencies.append(float(lat))

        thought = (r.get("thought") or "").strip()
        if thought:
            thoughts.append({"step": r.get("step"), "thought": thought})
            if re.search(r"死亡|被击败|倒地|you have died", thought, re.I):
                deaths += 1
                step_no = r.get("step")
                if isinstance(step_no, int):
                    death_steps.append(step_no)

    # 死亡循环：任意 DEATH_LOOP_COUNT 次死亡落在 DEATH_LOOP_WINDOW 步内
    death_loop = any(
        death_steps[i + DEATH_LOOP_COUNT - 1] - death_steps[i] <= DEATH_LOOP_WINDOW
        for i in range(max(0, len(death_steps) - DEATH_LOOP_COUNT + 1))
    )

    avg_lat = round(sum(latencies) / len(latencies)) if latencies else None
    max_lat = round(max(latencies)) if latencies else None

    reasons: list[str] = []
    if longest_idle >= STUCK_STREAK:
        reasons.append(f"连续 {longest_idle} 步无按键")
    if longest_repeat >= REPEAT_STREAK:
        reasons.append(f"连续 {longest_repeat} 步动作重复")
    if death_loop:
        reasons.append(f"{DEATH_LOOP_WINDOW} 步内死亡 ≥{DEATH_LOOP_COUNT} 次")

    return {
        "log": str(records[0].get("log_path", "")) if records else "",
        "steps": total,
        "no_key_steps": no_key,
        "click_steps": click,
        "potion_steps": potion,
        "pure_idle_steps": pure_idle,
        "longest_idle_streak": longest_idle,
        "longest_repeat_streak": longest_repeat,
        "deaths_in_thoughts": deaths,
        "death_loop": death_loop,
        "stuck": bool(reasons),
        "stuck_reasons": reasons,
        "latency_avg_ms": avg_lat,
        "latency_max_ms": max_lat,
        "thoughts": thoughts,
    }


def format_digest(d: dict, max_thoughts: int = 20) -> str:
    lines = [
        "# Lumine2 单局日志摘要",
        "",
        "## 统计",
        f"- 总步数: {d['steps']}",
        f"- 无按键的步: {d['no_key_steps']} ({d['no_key_steps'] * 100 // max(d['steps'], 1)}%)",
        f"- 有点击的步: {d['click_steps']}",
        f"- 喝药的步: {d['potion_steps']}",
        f"- 完全空转(无键无鼠标): {d['pure_idle_steps']}",
        f"- 最长连续无按键: {d['longest_idle_streak']} 步",
        f"- 最长连续重复动作: {d['longest_repeat_streak']} 步",
        f"- 判定卡住: {'是' if d['stuck'] else '否'}"
        + (f"（{'；'.join(d['stuck_reasons'])}）" if d["stuck"] else ""),
        f"- 思考里出现死亡: {d['deaths_in_thoughts']} 次"
        + ("（存在死亡循环）" if d["death_loop"] else ""),
        f"- 推理延迟: avg={d['latency_avg_ms']}ms max={d['latency_max_ms']}ms",
        "",
        "## 模型的思考链（它自己说出的理解）",
    ]
    for t in d["thoughts"][:max_thoughts]:
        text = re.sub(r"\s+", " ", t["thought"])[:300]
        lines.append(f"- 步{t['step']}: {text}")
    if len(d["thoughts"]) > max_thoughts:
        lines.append(f"- ...（共 {len(d['thoughts'])} 条，已截断）")
    return "\n".join(lines)


# --------------------------------------------------------------------------- 多局趋势
def trend(paths: list[Path]) -> str:
    """对比多局日志（按给定顺序，最旧在前），用来验证提示词改动是否有效。"""
    rows: list[tuple[str, dict]] = []
    for p in paths:
        records = load_jsonl(p)
        if not records:
            continue
        rows.append((p.name, digest(records)))
    if not rows:
        return "没有可解析的日志"

    def pct(d: dict) -> int:
        return d["no_key_steps"] * 100 // max(d["steps"], 1)

    header = ("日志", "步数", "无按键%", "点击", "喝药", "最长无按键", "最长重复", "死亡", "卡住", "延迟avg")
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for name, d in rows:
        lines.append("| " + " | ".join([
            name,
            str(d["steps"]),
            f"{pct(d)}%",
            str(d["click_steps"]),
            str(d["potion_steps"]),
            str(d["longest_idle_streak"]),
            str(d["longest_repeat_streak"]),
            str(d["deaths_in_thoughts"]),
            "是" if d["stuck"] else "否",
            f"{d['latency_avg_ms']}ms",
        ]) + " |")

    if len(rows) > 1:
        first_name, first = rows[0]
        last_name, last = rows[-1]
        lines.append("")
        lines.append(f"**变化：{first_name} → {last_name}**")

        def delta(label: str, a: int, b: int, unit: str = "") -> None:
            sign = "+" if b - a >= 0 else ""
            lines.append(f"- {label}: {a}{unit} → {b}{unit}（{sign}{b - a}{unit}）")

        delta("无按键比例", pct(first), pct(last), "%")
        delta("最长连续无按键", first["longest_idle_streak"], last["longest_idle_streak"], " 步")
        delta("最长连续重复动作", first["longest_repeat_streak"], last["longest_repeat_streak"], " 步")
        delta("喝药次数", first["potion_steps"], last["potion_steps"], " 次")
        delta("死亡次数", first["deaths_in_thoughts"], last["deaths_in_thoughts"], " 次")
        delta("平均延迟", first["latency_avg_ms"] or 0, last["latency_avg_ms"] or 0, " ms")

        improved = pct(last) < pct(first) or (first["stuck"] and not last["stuck"])
        lines.append("")
        lines.append("结论: " + ("有改善" if improved else "未观察到改善，建议换个方向改提示词"))

    return "\n".join(lines)


# --------------------------------------------------------------------------- 卡住判定
def stuck_exit_code(d: dict) -> int:
    """给 supervisor 用：0=正常，2=卡住。"""
    return 2 if d["stuck"] else 0


# --------------------------------------------------------------------------- 大模型诊断
SYSTEM_PROMPT = """你是游戏智能体的提示词工程师。你会收到一份「智能体单局日志摘要」和「当前的游戏提示词」。
你的任务：找出它为什么低效/失败，并提出 1~3 条**最小、可执行**的提示词改动。

硬性要求：
1. 只能改「当前进行的游戏」之后的内容（游戏段），契约头（输出格式、合法按键名）不能动。
2. 每条改动都必须说明依据（来自摘要里的哪条统计或哪条思考）。
3. 不要重复提示词里已有的规则；优先修正"事实错误"（按键含义、UI 行为）和"行为缺失"（不会放弃、不喝药、不动）。
4. 用中文，风格与现有提示词一致（简短、祈使句、可执行）。

只输出 JSON，不要任何解释文字：
{
  "diagnosis": "一句话诊断",
  "additions": ["新增规则1", "新增规则2"],
  "edits": [{"old": "提示词里原文的连续片段", "new": "替换后的文本"}]
}
若无需改动，additions 和 edits 都为空数组。"""


def call_llm(digest_md: str, prompt_text: str, *, url: str, key: str, model: str,
             timeout: int = 120) -> dict:
    payload = {
        "model": model,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content":
                f"{digest_md}\n\n---\n\n## 当前的游戏提示词\n\n```\n{prompt_text}\n```"},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    content = body["choices"][0]["message"]["content"]
    # 容忍 ```json 包裹
    match = re.search(r"\{[\s\S]*\}", content)
    if not match:
        raise ValueError(f"模型没有返回 JSON：{content[:400]}")
    return json.loads(match.group(0))


# --------------------------------------------------------------------------- 提示词边界与校验
def split_boundary(text: str) -> tuple[str, str]:
    idx = text.find(CONTRACT_MARKER)
    if idx < 0:
        raise ValueError(f"提示词缺少分界线 {CONTRACT_MARKER!r}，无法安全修改")
    return text[:idx], text[idx:]


def lint(text: str) -> tuple[list[str], list[str]]:
    """返回 (errors, warnings)。

    errors  —— 必须修，否则 apply 拒绝写入
    warnings —— 需要人工确认，默认不阻塞（--strict 才阻塞）

    注意：只在「游戏段」里检查。契约头本身会列出所有合法按键名，
    如果在头里查矛盾会全是误报。
    """
    errors: list[str] = []
    warnings: list[str] = []

    try:
        _header, body = split_boundary(text)
    except ValueError as exc:
        return [str(exc)], []

    # 体积
    size_kb = len(text.encode("utf-8")) / 1024
    if size_kb > MAX_PROMPT_KB * 1.5:
        errors.append(f"提示词 {size_kb:.1f}KB 过大（上限 {MAX_PROMPT_KB}KB 的 1.5 倍）")
    elif size_kb > MAX_PROMPT_KB:
        warnings.append(f"提示词 {size_kb:.1f}KB 超过 {MAX_PROMPT_KB}KB，注意力会稀释，建议蒸馏")

    # 必备小节（上游约定：游戏段必须说明"当前游戏的基础按键"）
    if "当前游戏的基础按键介绍" not in body:
        errors.append("缺少小节：当前游戏的基础按键介绍")

    # 同一个键的相反指令（只在游戏段查）
    # 收紧判定：否定词必须紧邻该键（"不要按 M"），否则"不許空著不動…Space"会误报；
    # 键位映射行（"主選單/暫停: Esc"）不算规则。
    for key in ("M", "Esc", "Tab", "Space", "One", "Two"):
        key_re = re.escape(key)
        neg_pat = re.compile(rf"(?:不要|別|禁止|嚴禁|禁用|切勿)[^。\n]{{0,6}}{key_re}")
        map_pat = re.compile(rf"[:：]\s*{key_re}\s*$")
        neg: list[str] = []
        pos: list[str] = []
        for raw in body.splitlines():
            s = raw.strip()
            if not re.search(rf"(?<![A-Za-z]){key_re}(?![A-Za-z])", s):
                continue
            if map_pat.search(s):
                continue
            (neg if neg_pat.search(s) else pos).append(s)
        if neg and pos:
            warnings.append(
                f"{key}: 可能矛盾（请人工确认）—— 否定句「{neg[0][:36]}」 vs 使用句「{pos[0][:36]}」")

    return errors, warnings


def apply_patch(text: str, patch: dict) -> tuple[str, list[str]]:
    """把 additions / edits 应用到游戏段，返回新文本和变更记录。"""
    header, body = split_boundary(text)
    changes: list[str] = []

    for edit in patch.get("edits") or []:
        old = edit.get("old", "")
        new = edit.get("new", "")
        if not old:
            continue
        if old not in body:
            changes.append(f"[跳过] 找不到原文片段: {old[:50]}")
            continue
        if body.count(old) > 1:
            changes.append(f"[跳过] 原文片段不唯一: {old[:50]}")
            continue
        body = body.replace(old, new, 1)
        changes.append(f"[已改] {old[:40]} -> {new[:40]}")

    additions = [a for a in (patch.get("additions") or []) if a and a.strip()]
    if additions:
        # 追加到「行动原则」小节末尾；没有该小节就追加到游戏段末尾
        anchor = "**行动原则**"
        if anchor in body:
            idx = body.find(anchor)
            nxt = body.find("\n**", idx + len(anchor))
            insert_at = len(body) if nxt < 0 else nxt
            block = "".join(f"\n- {a.strip()}" for a in additions) + "\n"
            body = body[:insert_at].rstrip("\n") + block + body[insert_at:]
        else:
            body = body.rstrip("\n") + "\n" + "".join(f"- {a.strip()}\n" for a in additions)
        changes.append(f"[新增] {len(additions)} 条规则")

    return header + body, changes


# --------------------------------------------------------------------------- CLI
def cmd_digest(args) -> int:
    records = load_jsonl(Path(args.log))
    if not records:
        print(f"日志为空或无法解析: {args.log}", file=sys.stderr)
        return 1
    d = digest(records)
    text = format_digest(d, args.max_thoughts)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"摘要已写入 {args.out}")
    else:
        print(text)
    if args.stuck_exit and d["stuck"]:
        return 2
    return 0


def cmd_trend(args) -> int:
    if args.logs:
        files = [Path(x) for x in args.logs]
    else:
        dir_path = Path(args.dir or "")
        if not dir_path.is_dir():
            print(f"目录不存在: {args.dir}", file=sys.stderr)
            return 1
        files = sorted(dir_path.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        # 排除服务端自己写的 *.server.jsonl
        files = [p for p in files if not p.name.endswith(".server.jsonl")]
    if args.count:
        files = files[-args.count:]
    if not files:
        print("没有找到日志", file=sys.stderr)
        return 1
    print(trend(files))
    return 0


def cmd_propose(args) -> int:
    records = load_jsonl(Path(args.log))
    d = digest(records)
    digest_md = format_digest(d, args.max_thoughts)
    prompt_text = Path(args.prompt).read_text(encoding="utf-8-sig")

    url = args.llm_url or os.environ.get("LLM_API_URL", "")
    key = args.llm_key or os.environ.get("LLM_API_KEY", "")
    model = args.llm_model or os.environ.get("LLM_MODEL", "")
    if not (url and key and model):
        print("缺少大模型配置：用 --llm-url/--llm-key/--llm-model 或环境变量 "
              "LLM_API_URL / LLM_API_KEY / LLM_MODEL", file=sys.stderr)
        return 1

    patch = call_llm(digest_md, prompt_text, url=url, key=key, model=model)
    out = Path(args.out or "patch.json")
    out.write_text(json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(patch, ensure_ascii=False, indent=2))
    print(f"\n改动建议已写入 {out}；确认后执行：python evolve.py apply --prompt {args.prompt} --patch {out}")
    return 0


def cmd_apply(args) -> int:
    prompt_path = Path(args.prompt)
    original = prompt_path.read_text(encoding="utf-8-sig")
    patch = json.loads(Path(args.patch).read_text(encoding="utf-8-sig"))

    updated, changes = apply_patch(original, patch)
    header_before, _ = split_boundary(original)
    header_after, _ = split_boundary(updated)
    if header_before != header_after:
        print("拒绝写入：契约头被改动（这是训练格式，不能改）", file=sys.stderr)
        return 1

    errors, warnings = lint(updated)
    for w in warnings:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[ERROR] {e}", file=sys.stderr)
    if errors:
        print("存在错误，拒绝写入。", file=sys.stderr)
        return 1
    if warnings and args.strict:
        print("存在告警（--strict 模式），未写入。确认无误后去掉 --strict。", file=sys.stderr)
        return 1

    backup = prompt_path.with_suffix(prompt_path.suffix + f".bak-{time.strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(prompt_path, backup)
    if not args.dry_run:
        prompt_path.write_text(updated, encoding="utf-8")
        print(f"已写入 {prompt_path}（备份: {backup.name}）")
    else:
        print("[dry-run] 未写入")
    for c in changes:
        print("  " + c)
    return 0


def cmd_lint(args) -> int:
    text = Path(args.prompt).read_text(encoding="utf-8-sig")
    errors, warnings = lint(text)
    header, body = split_boundary(text)
    size_kb = len(text.encode("utf-8")) / 1024
    print(f"契约头 {len(header.splitlines())} 行 | 游戏段 {len(body.splitlines())} 行 | 总计 {size_kb:.1f}KB")
    for w in warnings:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[ERROR] {e}")
    if not errors and not warnings:
        print("OK: 没有发现问题")
    return 1 if errors else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Lumine2 提示词自进化工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("digest", help="分析单局日志")
    p.add_argument("--log", required=True)
    p.add_argument("--out")
    p.add_argument("--max-thoughts", type=int, default=20)
    p.add_argument("--stuck-exit", action="store_true", help="卡住时返回退出码 2（给 supervisor 用）")
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("trend", help="对比多局日志，验证提示词改动是否有效")
    p.add_argument("--dir", help="日志目录（默认扫描该目录下所有 .jsonl）")
    p.add_argument("--logs", nargs="*", help="直接指定日志文件，覆盖 --dir 扫描")
    p.add_argument("--count", type=int, default=5, help="取最近 N 局，默认 5")
    p.set_defaults(func=cmd_trend)

    p = sub.add_parser("propose", help="用大模型生成改动建议")
    p.add_argument("--log", required=True)
    p.add_argument("--prompt", required=True)
    p.add_argument("--out", default="patch.json")
    p.add_argument("--max-thoughts", type=int, default=20)
    p.add_argument("--llm-url")
    p.add_argument("--llm-key")
    p.add_argument("--llm-model")
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("apply", help="安全应用改动")
    p.add_argument("--prompt", required=True)
    p.add_argument("--patch", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--strict", action="store_true", help="有告警时也拒绝写入")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("lint", help="检查提示词")
    p.add_argument("--prompt", required=True)
    p.set_defaults(func=cmd_lint)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
