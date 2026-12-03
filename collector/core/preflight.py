#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动自检：每轮开跑前检查关键文件在不在。

野哥 2026-12-03 定：他挪位置不会删文件，但代码会静默跑空。所以要提前报。
  · 缺文件 → 明确写「XX 不见了，可能是挪位置，请提供新路径」，不静默跳过
  · 分两级：fatal（缺了整个轮次没法跑）/ warn（缺了某个源跑不了，其他源照跑）

用法：
  from core.preflight import check_all, report
  ok, problems = check_all()
  report(problems)
"""
import io
import os

# ---------- 关键文件清单 ----------
# level: fatal = 缺了整轮没法跑；warn = 缺了某源跑不了，其他源照跑
CRITICAL = [
    # 文档（配置来源）
    dict(path=r"E:\Google Drive\Agent 规则\07-定时任务\00-DSH-多源收集-总说明.md",
         level="fatal", what="总说明（源清单表是配置来源）",
         owner="多源收集"),
    dict(path=r"E:\Google Drive\Agent 规则\07-定时任务\00-DSH 取X帖子指令.md",
         level="warn", what="X 收集名单（27 个账号）",
         owner="X 收集（b35）"),

    # 状态文件
    dict(path=r"F:\Program Files\DS Harness Timing Space\collector\state\seen_items.json",
         level="warn", what="全源去重台账",
         owner="全部源（缺了会重复抓）"),
    dict(path=r"F:\Program Files\DS Harness Timing Space\state\x_main_watermark.txt",
         level="warn", what="X 主号水位线",
         owner="X 收集（b35）"),
    dict(path=r"E:\Google Drive\Agent 收集\a20 B站\DSH用 B站转写水位线.md",
         level="warn", what="B站 29 UP 名单 + 水位线",
         owner="B站（b40）"),
    dict(path=r"E:\Google Drive\Agent 收集\b35-b36 X\DSH用 已保存帖子ID.md",
         level="warn", what="X 去重文件",
         owner="X 收集（b35/b38）"),
    dict(path=r"E:\Google Drive\Agent 收集\b35-b36 X\引用索引.json",
         level="warn", what="X 被引用帖缓存",
         owner="X 收集（b35）"),

    # 登录态
    dict(path=r"F:\Program Files\DS Harness Space\Cookies 账号信息\www.bilibili.com_cookies.txt",
         level="warn", what="B站登录态",
         owner="B站（b40）"),
    dict(path=r"F:\Program Files\DS Harness Space\Cookies 账号信息\x.com_cookies.大号.txt",
         level="warn", what="X 主号登录态",
         owner="X 收集（b35）"),
    dict(path=r"F:\Program Files\DS Harness Space\Cookies 账号信息\xworkmind.com_cookies.txt",
         level="warn", what="创意工坊登录态",
         owner="创意工坊（b38）"),
]


def check_all(extra=None):
    """检查所有关键文件。

    返回 (ok, problems)
      ok        ：没有 fatal 问题
      problems  ：[{path, level, what, owner}, ...]
    """
    problems = []
    for item in CRITICAL + (extra or []):
        if not os.path.exists(item["path"]):
            problems.append(item)
    ok = not any(p["level"] == "fatal" for p in problems)
    return ok, problems


def report(problems, quiet_if_ok=True):
    """把缺失情况打印出来。"""
    if not problems:
        if not quiet_if_ok:
            print("[自检] 关键文件齐全")
        return

    fatal = [p for p in problems if p["level"] == "fatal"]
    warn = [p for p in problems if p["level"] != "fatal"]

    if fatal:
        print("=" * 66)
        print("[自检] ❌ 缺关键文件，整轮可能跑不了：")
        for p in fatal:
            print("  · %s" % p["what"])
            print("    路径：%s" % p["path"])
            print("    影响：%s" % p["owner"])
        print("  → 可能是挪位置了（野哥说他不删文件）。请提供新路径，我改代码。")
        print("=" * 66)

    if warn:
        print("[自检] ⚠️ 这些文件不见了，对应源会跳过（其他源照跑）：")
        for p in warn:
            print("  · %s" % p["what"])
            print("    路径：%s" % p["path"])
            print("    影响：%s" % p["owner"])
        print("  → 可能是挪位置了。请提供新路径，我改代码。")


def gate(problems, raise_on_fatal=True):
    """fatal 时抛异常（阻止整轮空跑）；warn 只提示。"""
    fatal = [p for p in problems if p["level"] == "fatal"]
    if fatal and raise_on_fatal:
        names = "、".join(p["what"] for p in fatal)
        raise FileNotFoundError(
            "启动自检失败，缺关键文件：%s\n"
            "可能是挪位置了。请提供新路径。" % names)