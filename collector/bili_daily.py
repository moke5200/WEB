#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""B站白天流程（跟着采集轮跑）：

对每个 UP 的新视频：
  1) 查字幕（WBI）：有 ai-zh 字幕 → 直接取回存文稿（.md）
  2) 无字幕 → yt-dlp 下载音频到 audio_queue/ 排队，等凌晨3点转写
  3) 充电专属 → 跳过（拿不到音频）

去重：全部记进统一台账（platform=bilibili, post_id=BV号），处理过的不再碰。
输出文稿：E:\Google Drive\Agent 收集\a20 B站\<UP名>\<标题>.md
音频队列：collector/state/audio_queue/ 下 <BV号>.m4a + <BV号>.json(元数据)

水位线（倒序追加，---分隔，增量读取前 N 条，避免每次读整个文档）：
  时间：2026-11-29 11:00
  UP主：瓜子项目社
  UID：3546785467337088
  已扫到BV：BV1Xjsq6WEc3
  发布日期：2026-11-20
  ---
  时间：2026-11-29 11:00
  UP主：网赚库
  ...

用法：python bili_daily.py [--dry-run] [--max N] [--ups 名单1,名单2] [--full-scan]
"""
import datetime
import http.cookiejar
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding='utf-8')
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from core.wbi import Wbi
from core.ledger import Ledger

CK = r"F:\Program Files\DS Harness Space\Cookies 账号信息\www.bilibili.com_cookies.txt"
INSTR = r"E:\Google Drive\Agent 规则\07-定时任务\00-DSH-多源信息收集指令.md"
WATERLINE = r"E:\Google Drive\Agent 收集\a20 B站\DSH用 B站转写水位线.md"
OUTROOT = r"E:\Google Drive\Agent 收集\a20 B站"
AUDIO_Q = os.path.join(HERE, "state", "audio_queue")
PY = sys.executable

# 仅读前 N 条水位线记录（倒序，最新在上），避免每次读整个文档
WL_MAX_RECORDS = 200


def load_ups():
    """从整合指令「UP主名单」表读（29 个，含 11-28 新加的瓜子项目社/网赚库）。
    他们的 UID 在表里；没写的从水位线表补。"""
    ups, seen = [], set()
    if os.path.exists(INSTR):
        txt = io.open(INSTR, encoding='utf-8').read()
        sec = txt.split('### UP主名单', 1)[-1].split('### 待转写链接清单', 1)[0] \
            if '### UP主名单' in txt else ''
        for m in re.finditer(r'\|\s*\d+\s*\|\s*([^|]+?)\s*\|\s*(\d+)?\s*\|', sec):
            name, uid = m.group(1).strip(), (m.group(2) or '').strip()
            if name and name not in seen:
                seen.add(name); ups.append((name, uid))
    if os.path.exists(INSTR):
        txt = io.open(INSTR, encoding='utf-8').read()
        sec = txt.split('### UP主清单', 1)[-1].split('---', 1)[0] if '### UP主清单' in txt else ''
        for m in re.finditer(r'\|\s*\d+\s*\|\s*([^|]+?)\s*\|\s*https://space\.bilibili\.com/(\d+)', sec):
            name, uid = m.group(1).strip(), m.group(2)
            if name not in seen:
                seen.add(name); ups.append((name, uid))
            else:
                idx = [u[0] for u in ups].index(name)
                if not ups[idx][1]:
                    ups[idx] = (name, uid)
    if os.path.exists(WATERLINE):
        txt = io.open(WATERLINE, encoding='utf-8').read()
        for m in re.finditer(r'\|\s*\d+\s*\|\s*([^|]+?)\s*\|\s*https://space\.bilibili\.com/(\d+)', txt):
            name, uid = m.group(1).strip(), m.group(2)
            if name in seen:
                idx = [u[0] for u in ups].index(name)
                if not ups[idx][1]:
                    ups[idx] = (name, uid)
            else:
                seen.add(name); ups.append((name, uid))
    return [(n, u) for n, u in ups if u]


def safe_name(s, n=80):
    return re.sub(r'[\\/:*?"<>|]', '-', (s or '').strip())[:n]


def save_subtitle_md(owner, title, bvid, lines):
    """存字幕文稿到 UP 文件夹。"""
    outdir = os.path.join(OUTROOT, owner)
    os.makedirs(outdir, exist_ok=True)
    fp = os.path.join(outdir, safe_name(title) + ".md")
    base = fp[:-3]; i = 1
    while os.path.exists(fp):
        i += 1; fp = "%s_%02d.md" % (base, i)
    head = ("# %s\n\n- 原视频：https://www.bilibili.com/video/%s/\n"
            "- UP主：%s\n- 来源：B站 AI 字幕\n- 转存：%s\n\n---\n\n") % (
        title, bvid, owner, datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    io.open(fp, 'w', encoding='utf-8').write(head + "\n".join(lines) + "\n")
    return fp


def get_subtitle(wbi, bvid):
    """返回 (title, subtitle_lines) 或 (title, None)。None=无字幕。"""
    v = wbi.get_json("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid, gap=2)
    d = v.get("data") or {}
    if d.get("is_upower_exclusive"):
        return (d.get("title") or bvid), "CHARGE"
    aid, cid = d.get("aid"), d.get("cid")
    if not aid or not cid:
        return (d.get("title") or bvid), None
    u = wbi.sign_url("/x/player/wbi/v2", {"aid": aid, "bvid": bvid, "cid": cid})
    p = wbi.get_json(u, gap=2)
    pd = p.get("data") or {}
    subs = ((pd.get("subtitle") or {}).get("subtitles") or [])
    if not subs:
        return (d.get("title") or bvid), None
    target = next((s for s in subs if s.get("lan") == "ai-zh"), subs[0])
    url = target.get("subtitle_url") or ""
    if url.startswith("//"):
        url = "https:" + url
    if not url:
        return (d.get("title") or bvid), None
    sj = wbi.get_json(url, gap=2)
    body = sj.get("body") or []
    lines = [x.get("content", "") for x in body if x.get("content")]
    return (d.get("title") or bvid), lines


def download_audio(bvid, meta):
    """yt-dlp 下音频到队列。返回是否成功。"""
    outtmpl = os.path.join(AUDIO_Q, bvid + ".%(ext)s")
    cmd = [PY, "-m", "yt_dlp", "-f", "bestaudio", "-o", outtmpl, "--no-warnings",
           "https://www.bilibili.com/video/%s/" % bvid]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
        if r.returncode != 0:
            print("    [bili] yt-dlp 失败 %s: %s" % (bvid, r.stderr.decode('utf-8', 'replace')[-200:]), flush=True)
            return False
        mf = os.path.join(AUDIO_Q, bvid + ".json")
        io.open(mf, 'w', encoding='utf-8').write(json.dumps(meta, ensure_ascii=False, indent=1))
        return True
    except Exception as e:
        print("    [bili] 下载异常 %s: %s" % (bvid, str(e)[:100]), flush=True)
        return False


# ---------- 水位线：倒序追加，---分隔，增量读取 ----------


def read_wl_records(filepath, max_records=WL_MAX_RECORDS):
    """只读前 max_records 条记录（倒序，最新在上），避免读整个文档。

    返回：{UP名: 已扫到BV}。
    """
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
            count += 1
            if count >= max_records:
                break
    return wl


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


def main():
    dry = '--dry-run' in sys.argv
    # 启动自检：关键文件在不在
    try:
        from core import preflight
        _ok, _probs = preflight.check_all()
        preflight.report(_probs)
    except Exception as _e:
        print('[自检] 跳过（%s）' % str(_e)[:60], flush=True)
    full_scan = '--full-scan' in sys.argv   # 新UP回填：翻页直到 2026-06-01
    import datetime as _dt
    CUTOFF_TS = int(_dt.datetime(2026, 6, 1, tzinfo=_dt.timezone.utc).timestamp())
    max_n = 10
    if '--max' in sys.argv:
        try:
            max_n = int(sys.argv[sys.argv.index('--max') + 1])
        except Exception:
            pass

    ups = load_ups()
    if '--ups' in sys.argv:
        only = sys.argv[sys.argv.index('--ups') + 1].split(',')
        ups = [(n, u) for n, u in ups if n in only]
        print('只处理指定UP：%s' % ', '.join(n for n, _ in ups), flush=True)
    os.makedirs(AUDIO_Q, exist_ok=True)
    jar = http.cookiejar.MozillaCookieJar(CK)
    jar.load(ignore_discard=True, ignore_expires=True)
    wbi = Wbi(jar, gap=6)
    ok, uname = wbi.login_ok()
    if not ok:
        print("B站登录态失效，退出", flush=True)
        sys.exit(1)
    print("B站白天流程 | 登录 %s | %d 个UP" % (uname, len(ups)), flush=True)

    lg = Ledger()
    # 仅读前 WL_MAX_RECORDS 条水位线（倒序，最新在上）
    wl = read_wl_records(WATERLINE, WL_MAX_RECORDS)

    processed = 0
    newest_bv = {}      # name -> (bv, date) 本轮扫到的最新
    now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    today_str = datetime.datetime.now().strftime('%Y-%m-%d')
    for name, uid in ups:
        if processed >= max_n:
            break
        try:
            vlist = []
            max_pages = 30 if full_scan else 1
            for pn in range(1, max_pages + 1):
                url = wbi.sign_url("/x/space/wbi/arc/search",
                                   {"mid": uid, "ps": 30, "pn": pn})
                d = wbi.get_json(url)
                page = (((d.get("data") or {}).get("list") or {}).get("vlist") or [])
                if not page:
                    break
                vlist.extend(page)
                if not full_scan:
                    break
                if page[-1].get("created", 0) < CUTOFF_TS:
                    break
            # 从最新往下，遇到水位线就停（full_scan 时用 6/1 截止）
            for v in vlist:
                if processed >= max_n:
                    break
                bvid = v.get("bvid") or ""
                if not bvid:
                    continue
                created = v.get("created") or 0
                if full_scan and created and created < CUTOFF_TS:
                    break
                if bvid == wl.get(name):
                    break
                if lg.is_seen("bilibili", bvid, None):
                    continue
                if dry:
                    print("    [dry] %s | %s | %s" % (name, bvid, (v.get('title') or '')[:40]), flush=True)
                    processed += 1
                    continue
                title, subs = get_subtitle(wbi, bvid)
                if subs == "CHARGE":
                    lg.mark("bilibili", bvid, "https://www.bilibili.com/video/%s" % bvid, "bili_charge")
                    print("    [bili] %s 充电专属，跳过" % bvid, flush=True)
                elif subs:
                    fp = save_subtitle_md(name, title, bvid, subs)
                    lg.mark("bilibili", bvid, "https://www.bilibili.com/video/%s" % bvid, "bili_subtitle")
                    print("    [bili] %s 字幕 %d 行 → %s" % (bvid, len(subs), os.path.basename(fp)), flush=True)
                else:
                    meta = {"bvid": bvid, "up": name, "title": title,
                            "url": "https://www.bilibili.com/video/%s" % bvid,
                            "queued": now_str}
                    if download_audio(bvid, meta):
                        lg.mark("bilibili", bvid, meta["url"], "bili_audio_queued")
                        print("    [bili] %s 无字幕 → 音频已排队" % bvid, flush=True)
                processed += 1
        except Exception as e:
            print("    [bili] %s 处理失败: %s" % (name, str(e)[:100]), flush=True)
        # 记本轮该 UP 扫到的最新 BV（第一条即最新，无论是否已处理过）
        if vlist:
            top = vlist[0]
            tb = top.get("bvid") or ""
            tc = top.get("created") or 0
            if tb and tc:
                newest_bv[name] = (tb, datetime.datetime.fromtimestamp(
                    tc, datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d'))

    if not dry:
        lg.save()
        if newest_bv:
            new_records = []
            for name, (bv, date) in newest_bv.items():
                uid = ''
                for n, u in ups:
                    if n == name:
                        uid = u
                        break
                new_records.append({
                    '时间': now_str,
                    'UP主': name,
                    'UID': uid,
                    '已扫到BV': bv,
                    '发布日期': date,
                })
            append_wl_records(WATERLINE, new_records)
            print("  水位线已追加 %d 个 UP（头部，最新在上）" % len(new_records), flush=True)
    print("本轮处理 %d 个视频" % processed, flush=True)


if __name__ == '__main__':
    main()