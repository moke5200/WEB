#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用水位线模块：倒序追加、---分隔、增量读取。

统一格式：
  # 文档名
  > 说明
  ---
  时间：2026-11-29 11:00
  UP主：瓜子项目社
  UID：3546785467337088
  已扫到BV：BV1Xjsq6WEc3
  发布日期：2026-11-20
  ---
  时间：2026-11-29 11:00
  UP主：网赚库
  ...
"""
import os
import io
import re
import datetime

SEP = '---'
WL_MAX_RECORDS = 200


def read_watermark(filepath, max_records=WL_MAX_RECORDS):
    """兼容别名：读取水位线（倒序+---分隔，增量读取前 N 条）。"""
    return read_wl_records(filepath, max_records)


def read_wl_records(filepath, max_records=WL_MAX_RECORDS):
    if not os.path.exists(filepath):
        return {}
    txt = io.open(filepath, encoding='utf-8').read()
    parts = txt.split('---')
    if len(parts) <= 1:
        return {}
    # parts[0] 是头部，parts[1:] 是记录段
    wl = {}
    count = 0
    for seg in parts[1:]:
        seg = seg.strip()
        if not seg:
            continue
        name = None
        bv = None
        for line in seg.splitlines():
            line = line.strip()
            if line.startswith('UP主：'):
                name = line[3:].strip()
            elif line.startswith('已扫到BV：'):
                bv = line[6:].strip()
        if name and bv:
            wl[name] = bv
    return wl


def append_watermark(filepath, new_records, header=None):
    """兼容别名：把新记录追加到文件头部（最新在上）。"""
    return append_wl_records(filepath, new_records, header)


def append_wl_records(filepath, new_records, header=None):
    """把新记录追加到文件头部（最新在上），保留旧记录。

    new_records: 列表，每项为 dict，建议包含 时间、UP主、UID、已扫到BV、发布日期。
    """
    if header is None:
        header = [
            '# DSH用 B站转写水位线',
            '> 各 UP主已扫到哪条视频，下轮从水位线继续。DSH 自动维护。',
            '> 格式：倒序追加，最新在上；--- 分隔；增量读取读前 N 条',
            '---'
        ]
    # 读旧内容（去掉头部后的记录体）
    old_body = ''
    if os.path.exists(filepath):
        txt = io.open(filepath, encoding='utf-8').read()
        parts = txt.split('---')
        if len(parts) > 1:
            old_body = '---'.join(parts[1:])
    # 新记录段
    new_segs = []
    for r in new_records:
        seg = (
            '时间：%s\n'
            'UP主：%s\n'
            'UID：%s\n'
            '已扫到BV：%s\n'
            '发布日期：%s'
        ) % (r.get('时间', ''), r.get('UP主', ''), r.get('UID', ''),
             r.get('已扫到BV', ''), r.get('发布日期', ''))
        new_segs.append(seg)
    # 组装：头部 + 新记录 + 旧记录体
    out_lines = header + [''] + new_segs + [''] + [old_body.strip()] if old_body.strip() else header + [''] + new_segs
    io.open(filepath, 'w', encoding='utf-8').write('\n'.join(out_lines).rstrip() + '\n')