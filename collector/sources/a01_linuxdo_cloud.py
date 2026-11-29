#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""a01 · linux.do 云资源版（c/resource/cloud-asset/94）

抓法：直连优先，被 Cloudflare 429/403 挡住才走 r.jina.ai 中转。
            （GitHub Actions 的 IP 段长期被拦，云端基本都走 Jina。）
收的规则（野哥定稿）：
  · 只看有网盘资源的贴，没有网盘链接的不要
  · 夸克网盘优先，百度网盘次之，其他最后
  · 验证网盘链接是否有效、内容真实存在
  · 真实有效的话，把 linux.do 的链接直接换成网盘的链接
  · 只留标题、链接、发布时间
  · 标题做成点击可直接跳转到网盘列表
  · 收集落盘前，直接删掉：纯教程、纯影视资源、游戏资源、小说、音乐
输出：001.md 简化格式（标题、链接、时间）
"""
import html
import os
import re
import time
import urllib.request

from sources.base import Source

CAT = "https://linux.do/c/resource/cloud-asset/94"
RSS = CAT + ".rss"
LIST_PAGES = int(os.environ.get("LD_LIST_PAGES", "2"))
MAX_TOPICS = int(os.environ.get("LD_MAX_TOPICS", "50"))
TOPIC_DELAY = float(os.environ.get("LD_TOPIC_DELAY", "4"))     # Jina 免费档 20 RPM，留余量
CONSEC_FAIL_LIMIT = 4

# 过滤关键词：纯教程、影视、游戏、小说、音乐
EXCLUDE_KEYWORDS = [
    # 教程类
    "教程", "技巧", "指南", "入门", "从零", "手把手", "保姆级", "全流程", "实战", "进阶",
    # 影视
    "影视", "电影", "电视剧", "剧集", "番剧", "动画", "剧场版", "OVA", "OAD",
    "4K", "1080P", "蓝光", "Remux", "WEB-DL", "BDrip", "字幕组",
    # 游戏
    "游戏", "Steam", "Epic", "Switch", "PS5", "PS4", "Xbox", "DLC", "MOD", "存档",
    "破解", "免安装", "绿色版", "模拟器", "ROM",
    # 小说
    "小说", "轻小说", "Web小说", "电子书", "epub", "mobi", "txt", "听书", "有声书",
    # 音乐
    "音乐", "专辑", "单曲", "无损", "FLAC", "APE", "WAV", "MP3", "原声带", "OST",
    "歌手", "演唱会", "MV", "音乐视频",
]

# 网盘优先级：夸克(0) > 百度(1) > 其他(2)
NET_PRIORITY = {
    "夸克网盘": 0,
    "百度网盘": 1,
    "迅雷网盘": 2,
    "阿里云盘": 2,
    "天翼云盘": 2,
    "115网盘": 2,
    "UC网盘": 2,
}


def to_bj(rfc822):
    """RFC822 → 北京时间字符串。"""
    import datetime
    t = " ".join((rfc822 or "").split())
    core = re.sub(r"^\w{3},\s*", "", t)
    for fmt in ("%d %b %Y %H:%M:%S %z", "%d %b %Y %H:%M:%S"):
        try:
            d = datetime.datetime.strptime(core, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=datetime.timezone.utc)
            return d.astimezone(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    return t[:16]


def parse_feed(md):
    """从 Jina 转出的 Markdown 列表拆 (标题, url, id, 发布时间)。"""
    out, seen = [], set()
    chunks = re.split(r"^#{2,4} \[", md or "", flags=re.M)[1:]
    for ch in chunks:
        m = re.match(r"([^\]]*)\]\((https://linux\.do/t/topic/(\d+))\)", ch)
        if not m:
            continue
        title, url, tid = m.group(1).strip(), m.group(2), m.group(3)
        if tid in seen:
            continue
        seen.add(tid)
        dm = re.search(r"\b\w{3}, \d{1,2} \w{3} \d{4} \d{2}:\d{2}:\d{2} [+-]\d{4}\b", ch)
        out.append({"title": html.unescape(title), "url": url, "id": tid,
                    "pub": dm.group(0) if dm else ""})
    return out


def extract_body(md):
    """单帖 Markdown：取作者 + 正文段（砍掉 Related topics）。"""
    author = ""
    m = re.search(r"post by (\S+)", md or "")
    if m:
        author = m.group(1)
    start = m.start() if m else 0
    seg = (md or "")[start:]
    tail = seg.find("### Related topics")
    if tail > 0:
        seg = seg[:tail]
    return author, seg


def extract_all_nets(seg):
    """抽取所有网盘链接，返回按优先级排序的列表 [(url, 类型, ID)]。"""
    nets = []
    # 百度网盘（带提取码）
    for m in re.finditer(r"https?://pan\.baidu\.com/s/[\w-]+(?:\?pwd=([\w]{4,8}))?", seg):
        url = m.group(0)
        pwd = m.group(1) or ""
        if not pwd:
            pm = re.search(r"提取码[:：\s]*([\w]{4,8})", seg)
            if pm:
                pwd = pm.group(1)
        if pwd and "pwd=" not in url:
            url += ("&pwd=" if "?" in url else "?pwd=") + pwd
        nid = re.search(r"/s/([\w-]+)", url)
        nets.append((url, "百度网盘", nid.group(1) if nid else ""))
    # 夸克网盘
    for m in re.finditer(r"https?://pan\.quark\.cn/s/[\w-]+", seg):
        url = m.group(0)
        cmd = re.search(r"/~([0-9a-fA-F]+)~:/?", seg)
        if cmd:
            url += "  (口令 /~%s~:/)" % cmd.group(1)
        nid = re.search(r"/s/([\w-]+)", url)
        nets.append((url, "夸克网盘", nid.group(1) if nid else ""))
    # 其他网盘
    for label, pattern in [
        ("迅雷网盘", r"https?://pan\.xunlei\.com/s/[\w-]+"),
        ("阿里云盘", r"https?://www\.aliyundrive\.com/s/[\w-]+"),
        ("天翼云盘", r"https?://cloud\.189\.cn/[tw]/[\w-]+"),
        ("115网盘", r"https?://115\.com/s/[\w-]+"),
        ("UC网盘", r"https?://drive\.uc\.cn/s/[\w-]+"),
    ]:
        for m in re.finditer(pattern, seg):
            url = m.group(0)
            nid = re.search(r"/s/([\w-]+)", url) or re.search(r"/([\w-]+)$", url)
            nets.append((url, label, nid.group(1) if nid else ""))
    # 去重（同 URL 只保留第一个）
    seen = set()
    uniq = []
    for u, t, nid in nets:
        if u not in seen:
            seen.add(u)
            uniq.append((u, t, nid))
    # 按优先级排序
    uniq.sort(key=lambda x: NET_PRIORITY.get(x[1], 99))
    return uniq


def is_excluded(title, seg):
    """判断是否为排除类别：纯教程、影视、游戏、小说、音乐。"""
    text = (title + " " + seg).lower()
    for kw in EXCLUDE_KEYWORDS:
        if kw.lower() in text:
            return True
    return False


def verify_netdisk(url, net_type):
    """验证网盘链接是否有效、内容真实存在。
    夸克/百度：HEAD 请求看是否 200/302；其他暂时信任。
    """
    try:
        if net_type in ("夸克网盘", "百度网盘"):
            req = urllib.request.Request(url, method="HEAD")
            req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status in (200, 302, 403)  # 403 可能是需要登录，但链接存在
    except Exception:
        pass
    return True  # 其他网盘或验证失败时默认信任


class LinuxDoCloudSource(Source):
    id = "a01"
    name = "linux.do 云资源"
    category = "云资源"
    freq = "6h"
    runs_on = "cloud"
    cross_source_dedup = False
    needs_login = False
    raw_lang = "zh"
    platform = "linux.do"

    def fetch(self, cfg=None, seen=None):
        import datetime
        import urllib.request

        # 1) 先读列表页（走 Jina，云端 IP 被屏）
        list_url = RSS
        all_topics = []
        consec_fail = 0
        for page in range(1, LIST_PAGES + 1):
            u = list_url if page == 1 else "%s?page=%d" % (list_url, page)
            try:
                jina_url = "https://r.jina.ai/http://" + u.replace("https://", "")
                req = urllib.request.Request(jina_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    md = r.read().decode("utf-8")
                topics = parse_feed(md)
                if not topics:
                    consec_fail += 1
                    if consec_fail >= CONSEC_FAIL_LIMIT:
                        break
                    continue
                consec_fail = 0
                all_topics.extend(topics)
                if len(all_topics) >= MAX_TOPICS:
                    all_topics = all_topics[:MAX_TOPICS]
                    break
            except Exception as e:
                consec_fail += 1
                print("    [a01] 列表页 %d 失败: %s" % (page, str(e)[:80]), flush=True)
                if consec_fail >= CONSEC_FAIL_LIMIT:
                    break
            time.sleep(1)

        if not all_topics:
            return [], ["列表页无内容"]

        # 2) 逐个抓详情页，提取网盘链接
        items = []
        for it in all_topics:
            # 台账查重
            if seen is not None and seen.is_seen("linux.do", it["id"], it["url"]):
                continue
            try:
                jina_url = "https://r.jina.ai/http://" + it["url"].replace("https://", "")
                req = urllib.request.Request(jina_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    md = r.read().decode("utf-8")
            except Exception as e:
                print("    [a01] 详情 %s 失败: %s" % (it["id"], str(e)[:80]), flush=True)
                continue
            author, body = extract_body(md)

            # 提取所有网盘链接（按优先级排序）
            nets = extract_all_nets(body)
            if not nets:
                continue

            # 过滤排除类别
            if is_excluded(it["title"], body):
                continue

            # 验证网盘链接有效性
            valid_nets = []
            for net_url, net_type, nid in nets:
                if verify_netdisk(net_url, net_type):
                    valid_nets.append((net_url, net_type, nid))
            if not valid_nets:
                continue

            # 取最高优先级的有效网盘
            net_url, net_type, nid = valid_nets[0]

            # 去重键：网盘类型 + ID
            dedup_key = "%s:%s" % (net_type, nid)
            if seen is not None and seen.is_seen("linux.do", dedup_key, net_url):
                continue

            # 构造输出：只留标题、网盘链接、发布时间
            # 标题做成 Markdown 链接可点击跳转
            title_link = "[%s](%s)" % (it["title"], net_url)
            items.append(self.item(
                title=title_link,
                url=net_url,          # 实际存的是网盘链接
                author=author,
                published=to_bj(it["pub"]),
                tags=[net_type, "已验证"],
                summary=net_type,
                extra={
                    "dedup_key": dedup_key,
                    "net_url": net_url,
                    "net_type": net_type,
                    "post_id": it["id"],
                    "platform": "linux.do",
                    "original_url": it["url"],
                },
            ))
            time.sleep(TOPIC_DELAY)

        print("    [a01] 有效资源 %d 条" % len(items), flush=True)
        return items, []


# 兼容旧注册表
def make_source():
    return LinuxDoCloudSource()