#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档驱动配置：从总说明的源清单表读「编号 + 源名 + 频率 + 运行端」。

设计目的（野哥 2026-12-03 定）：
  · 文档是唯一配置源。野哥在文档里删一行 = 停掉那个源；改编号 = 文件夹名和落盘路径跟着改。
  · 编号改了要能自动迁移旧文件夹，不用手工搬。
  · 每个源独立，一个源坏了/删了完全不影响其他源。

用法：
  from config.doc_sources import load_sources, folder_name, migrate_folder
  srcs = load_sources()          # [{id, name, category, freq, runs_on, doc}, ...]
"""
import io
import os
import re

# 总说明文档（源清单表的唯一来源）
DOC_TOTAL = r"E:\Google Drive\Agent 规则\07-定时任务\00-DSH-多源收集-总说明.md"

# 输出根目录
COLLECT_ROOT = r"E:\Google Drive\Agent 收集"

# 编号 -> 旧文件夹名（迁移用；编号改了靠这个找旧夹）
# 结构：{新编号: [可能的旧文件夹名, ...]}
FOLDER_ALIAS = {
    "a01": ["a01 linux.do 云资源版", "a01-a02 linux.do"],
    "a02": ["a02 linux.do 福利版"],
    "a03": ["a03 什么值得买"],
    "a04": ["a04 少数派"],
    "a05": ["a05 反斗软件"],
    "a06": ["a06 GitHub Trending"],
    "a07": ["a07 小众软件"],
    "a08": ["a08 异次元"],
    "a09": ["a09 NodeSeek"],
    "a10": ["a10 V2EX 推广"],
    "a11": ["a11 aihot.news"],
    "a12": ["a12 AgentUseCases"],
    "a15": ["a15 HackerNews"],
    "a16": ["a16 Simon Willison"],
    "a18": ["a18 Epic 喜加一"],
    "a20": ["a20 B站", "a20 B站指定 UP 主投稿"],
    "a21": ["a21 知乎热榜"],
    "a24": ["a24 AI 平台免费额度（长期）"],
    "a26": ["a26 YouTube 精选博主 RSS"],
    "a30": ["a30 游戏相关", "a30 游戏挖掘（Epic 喜加一 + byrut + gamer520）"],
    "b29": ["b29 瑞客论坛"],
    "b35": ["b35-b36 X", "b35 X 主号（有用组）"],
    "b36": ["b35-b36 X", "b36 X 小号（排毒组）"],
    "b37": ["b37 小红书抖音热榜", "b37 小红书-抖音热榜"],
    "b38": ["b35-b36 X", "b38 X 创意工坊榜单"],
}

# 文件夹名覆盖：某些源的文件夹名不等于「编号 + 源名」
# 原因：野哥要求多个源共用一个文件夹（X 三条线、B站按 UP 分子文件夹）
FOLDER_NAME_OVERRIDE = {
    "a20": "a20 B站",           # 下面每个 UP 一个子文件夹
    "b35": "b35-b36 X",         # X 主号/小号/创意工坊共用
    "b36": "b35-b36 X",
    "b38": "b35-b36 X",
    # 名字太长或含特殊字符的，用短名（野哥现有夹名）
    "a30": "a30 游戏相关",
    "b37": "b37 小红书抖音热榜",
}


def load_sources(doc_path=DOC_TOTAL):
    """从总说明的「源清单总表」读源列表。

    表格格式：
      | a01 | linux.do 云资源版 | 云资源 | 6h | cloud | 03 |
    返回 [{id, name, category, freq, runs_on}, ...]
    """
    if not os.path.exists(doc_path):
        raise FileNotFoundError(
            "源清单文档不见了：%s\n"
            "这是配置文件，可能是挪位置了或误删。请提供新路径。" % doc_path)
    txt = io.open(doc_path, encoding="utf-8").read()
    m = re.search(r"## 三、源清单总表(.*?)(?=\n## |\Z)", txt, re.S)
    if not m:
        raise ValueError("在 %s 里没找到「## 三、源清单总表」这一节" % doc_path)
    sec = m.group(1)

    out = []
    for line in sec.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        sid, name, category, freq, runs_on = cells[0], cells[1], cells[2], cells[3], cells[4]
        # 跳过表头和分隔线
        if not re.match(r"^[a-zA-Z]\d+(-\w+)?$", sid):
            continue
        if runs_on not in ("cloud", "local"):
            continue
        out.append({
            "id": sid,
            "name": name,
            "category": category,
            "freq": freq,
            "runs_on": runs_on,
        })
    return out


def folder_name(sid, name):
    """文件夹名 = 编号 + 空格 + 源名。

    例外：FOLDER_NAME_OVERRIDE 里点名的源用固定名（X 三条线共用、B站按 UP 分子夹）。
    编号改了这里自动跟着变。
    """
    if sid in FOLDER_NAME_OVERRIDE:
        return FOLDER_NAME_OVERRIDE[sid]
    safe = re.sub(r'[\\/:*?"<>|]', "-", name or sid).strip()
    return ("%s %s" % (sid, safe))[:60]


def resolve_folder(sid, name, root=COLLECT_ROOT):
    """返回该源应该落盘的文件夹全路径，并处理编号变更后的迁移。

    逻辑：
      1. 目标夹 = root/编号 源名
      2. 如果目标夹不存在，但 FOLDER_ALIAS 里记的旧夹存在 -> 把旧夹改名成目标夹
      3. 返回目标夹路径（不存在也没关系，调用方 makedirs）
    """
    target = os.path.join(root, folder_name(sid, name))
    if os.path.isdir(target):
        return target

    # 编号可能改了，找旧夹
    for old in FOLDER_ALIAS.get(sid, []):
        old_path = os.path.join(root, old)
        if os.path.isdir(old_path) and old_path != target:
            try:
                os.rename(old_path, target)
                print("  [迁移] %s → %s" % (old, os.path.basename(target)))
                return target
            except Exception as e:
                print("  [迁移失败] %s → %s: %s" % (old, target, str(e)[:60]))
    return target
