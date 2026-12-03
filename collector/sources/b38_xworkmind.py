#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""b38 · X 创意工坊（xworkmind.com）榜单采集

野哥 2026-12-03 定：停掉人工挑账号的 X 收集，换成这个站的榜单（更全、带指标）。
  · 一天一次
  · 长文全要（6 个时间窗 × 5 个排序）
  · 推文榜 2 个（曝光/飙升，24h）
  · 没营养的删掉，其余全要（md 不占地方）
  · 输出到 b35-b36 X\X 有用帖子整理\（和现有 X 收集同目录）

关键参数（踩过的坑见 X创意工坊采集方案.md）：
  · 必须带 cookie（cookie 名 __Host-xws_session），否则跳登录
  · 每页条数用 &n=100，100 是上限，超了静默回落 20
  · 排序参数是 sort=（不是 tab=）
  · 长文卡片 <li data-card="article">，推文卡片 <li data-card="post">，结构不同要分开解析
  · 用 Python urllib（curl.exe 走 schannel 会 TLS 报错）
"""
import datetime
import html
import io
import json
import os
import re
import time
import urllib.request

from sources.base import Source

CK = r"F:\Program Files\DS Harness Space\Cookies 账号信息\xworkmind.com_cookies.txt"

# 输出目录：沿用现有 X 收集目录（野哥说以后自己再整理一轮）
OUT_DIR = r"E:\Google Drive\Agent 收集\b35-b36 X\X 有用帖子整理"
DEDUP_FILE = r"E:\Google Drive\Agent 收集\b35-b36 X\DSH用 已保存帖子ID.md"

BASE = "https://xworkmind.com/zh-CN"

# 野哥点名的 4 个 URL（长文 7d 默认 + 长文 24h + 推文曝光/飙升 24h）
# 另加长文其余时间窗（6 个窗口全覆盖），排序维度按默认收藏
URLS_ARTICLES = [
    ("长文榜 7天", "%s/rankings/articles?n=100" % BASE),
    ("长文榜 24小时", "%s/rankings/articles?window=24h&n=100" % BASE),
    ("长文榜 1小时", "%s/rankings/articles?window=1h&n=100" % BASE),
    ("长文榜 6小时", "%s/rankings/articles?window=6h&n=100" % BASE),
    ("长文榜 30天", "%s/rankings/articles?window=30d&n=100" % BASE),
    ("长文榜 全部", "%s/rankings/articles?window=all&n=100" % BASE),
]
URLS_POSTS = [
    ("推文曝光 24小时", "%s/rankings?window=24h&sort=views&n=100" % BASE),
    ("推文飙升 24小时", "%s/rankings?window=24h&sort=surge&n=100" % BASE),
]

DELAY = 3.0          # 每次请求间隔，别把人家站打挂
TIMEOUT = 90         # n=100 时 HTML 约 1.8MB，给足超时

# 没营养的：纯表情/单字/纯广告/纯引流
JUNK_PATTERNS = [
    r'^[\s\W]*$',                          # 只有符号/表情
    r'^(哈哈+|嗯+|哦+|好的?|收到|谢谢|支持|赞|顶|马克|mark|收藏了?)[\s\W]*$',
    r'^[a-zA-Z0-9]{1,3}$',                 # 1-3 个字符
]


def load_cookie():
    """从 Netscape cookie 文件取 xworkmind 的 cookie 字符串。"""
    if not os.path.exists(CK):
        raise FileNotFoundError(
            "创意工坊 cookie 不见了：%s\n"
            "这是登录态文件，可能是挪位置了或误删。请提供新路径。" % CK)
    pairs = []
    for line in io.open(CK, encoding='utf-8'):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split('\t')
        if len(parts) >= 7 and 'xworkmind' in parts[0]:
            pairs.append('%s=%s' % (parts[5], parts[6]))
    return '; '.join(pairs)


def fetch(url, cookie):
    req = urllib.request.Request(url)
    req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                 'AppleWebKit/537.36 Chrome/131.0 Safari/537.36')
    req.add_header('Cookie', cookie)
    req.add_header('Accept', 'text/html,application/xhtml+xml')
    req.add_header('Accept-Language', 'zh-CN,zh;q=0.9')
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode('utf-8', 'replace')


def _text(s):
    """去标签、反转义、压空白。"""
    s = re.sub(r'<[^>]+>', '', s or '')
    s = html.unescape(s)
    return re.sub(r'\s+', ' ', s).strip()


def _title_attr(frag, pattern):
    m = re.search(pattern, frag)
    return html.unescape(m.group(1)).strip() if m else ''


def _extract_items(page, kind):
    """通用解析：两处数据都要抓。

    1) SSR 渲染的 <li data-card="post|article">（前 20 条）
    2) RSC payload（script 里的 JSON 流，剩余条目）：
       每帖是一行，形如  60:["$","li","<statusID>",{"data-card":"post",...}
       正文/标题在 \"children\":\"...\" 里，长文会拆成多段。

    两处都按 status ID 去重。
    """
    out = []
    seen = set()

    # ---------- 1) SSR 卡片 ----------
    for chunk in re.split(r'<li[^>]*data-card="(?:post|article)"', page)[1:]:
        chunk = chunk.split('</li>')[0]
        m = re.search(r'https://x\.com/([^/"\s\\]+)/status/(\d+)', chunk)
        if not m:
            continue
        handle, pid = m.group(1), m.group(2)
        if pid in seen:
            continue
        seen.add(pid)
        out.append(_build_item(kind, handle, pid, chunk, rsc=False))

    # ---------- 2) RSC payload ----------
    # 先 unescape 整页里的 \\" 便于用普通引号正则
    unesc = page.replace('\\"', '"').replace('\\\\', '\\')

    # handle 索引：整页扫 x.com/{handle}/status/{id}，建 id -> handle 映射
    # （RSC 里 handle 常不在同一行，得全页找）
    id2handle = {}
    for hm in re.finditer(r'x\.com/([^/"\s\\]+)/status/(\d{15,20})', unesc):
        h, pid = hm.group(1), hm.group(2)
        if h not in ('i', 'web', 'intent'):
            id2handle.setdefault(pid, h)

    for m in re.finditer(r'"li","(\d{15,20})",\{"data-card":"(?:post|article)"', unesc):
        pid = m.group(1)
        if pid in seen:
            continue
        seen.add(pid)
        # 该帖的范围：本行到下一帖
        start = m.start()
        nxt = unesc.find('"li","', start + 10)
        chunk = unesc[start:nxt if nxt > 0 else start + 12000]

        handle = id2handle.get(pid, '')
        if not handle:
            hm = re.search(r'x\.com/([^/"\s\\]+)/status/%s' % pid, chunk)
            handle = hm.group(1) if hm else 'unknown'
        out.append(_build_item(kind, handle, pid, chunk, rsc=True))

    return out


def _build_item(kind, handle, pid, chunk, rsc=False):
    """从一块 HTML/JSON 片段里抽字段。"""
    item = {'id': pid, 'handle': handle,
            'url': 'https://x.com/%s/status/%s' % (handle, pid)}

    # 文本候选：SSR 的 >text<，RSC 的 "children":"text"，以及 RSC 里 \n 分隔的多段文本
    cands = []
    for m2 in re.finditer(r'>([^<>]{6,900})<', chunk):
        cands.append(html.unescape(m2.group(1)))
    for m2 in re.finditer(r'"children":"([^"\\]{6,900})"', chunk):
        cands.append(html.unescape(m2.group(1)))
    # RSC 里的长文本可能是 \"...\n...\n...\" 形式（含转义换行）
    for m2 in re.finditer(r'"children":"((?:[^"\\]|\\.){6,2000})"', chunk):
        raw = m2.group(1)
        raw = raw.replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')
        cands.append(raw)

    noise = re.compile(
        r'(分钟读完|第 \d+ 名|^收藏 |^浏览 |^回复 |^发布于|倍数|粉丝|看原帖|在 X 上打开'
        r'|^近 \d|^热度：|^写法标签|·\d+·\d{2}-\d{2}'
        r'|^\d{2}-\d{2} \d{2}:\d{2}$'
        r'|^[\d.]*万?粉丝'
        r'|^\d{4}年\d{1,2}月\d{1,2}日'
        r'|^转发 \+ 引用 \d+'
        r'|^收藏 \d+|^浏览 \d+|^赞 \d+'
        r')'
    )
    tag_only = re.compile(
        r'^(教程|值得收藏|羊毛|转发价值|观点加论据|清单|故事|纯文字|单个资源推荐'
        r'|自曝踩坑|引用帖|数据或价格开头|展示作品|提问|大胆断言|新闻转述|图片|视频)$')

    # 标签组合行（如「单个资源推荐 · 纯文字 · 数据或价格开头 · 引用帖」）
    tag_line = re.compile(
        r'^[\u4e00-\u9fff]+(?: · [\u4e00-\u9fff]+){2,}$')

    kept = []
    for t in cands:
        t = re.sub(r'\s+', ' ', t).strip()
        if not t or not re.search(r'[\u4e00-\u9fff a-zA-Z]', t):
            continue
        if noise.search(t) or tag_only.match(t) or tag_line.match(t):
            continue
        # 作者名 + 时间混在一起的行（如「momoai 12-03 14:38」）
        if re.match(r'^[\w.]+ \d{2}-\d{2} \d{2}:\d{2}$', t):
            continue
        kept.append(t)

    if kind == 'article':
        # 标题：最长且不像噪音的
        title = ''
        for t in kept:
            if len(t) > len(title):
                title = t
        item['title'] = title
        item['metric'] = _title_attr(chunk, r'title="(收藏 [^"]+)"')
        item['when'] = _title_attr(chunk, r'title="(\d{4}年\d{1,2}月\d{1,2}日[^"]*)"')
        item['tags'] = _text(' '.join(re.findall(r'data-tag="([^"]+)"', chunk)))
    else:
        # 正文：优先取最长的单段（真正的正文）；若被拆成多段则拼接
        # 先滤掉「作者名」「作者名 | 昵称」「标签组合」这类短噪音
        core = []
        for t in kept:
            if ' · ' in t and len(t) < 80:       # 标签组合行
                continue
            # 短句也算正文（短推文本来就短），只排除明显的作者名/昵称行
            if len(t) < 12 and not re.search(r'[。！？，]', t):
                continue
            core.append(t)
        if not core:
            core = [t for t in kept if len(t) >= 10]

        if not core:
            body = ''
        else:
            longest = max(core, key=len)
            # 若最长段明显占主导（超过其他段总长的一半），就只用它
            others = sum(len(t) for t in core if t is not longest)
            if len(longest) >= others:
                body = longest
            else:
                body = ''
                for t in core:
                    if body and (t in body or body.endswith(t)):
                        continue
                    body = (body + '\n' + t) if body else t
        item['text'] = body
        item['views'] = _title_attr(chunk, r'title="(浏览 [^"]+)"')
        item['delta'] = _title_attr(chunk, r'title="(近 1 小时 [^"]+)"')
        item['mult'] = _title_attr(chunk, r'title="([^"]*倍数[^"]*)"')
        item['when'] = _title_attr(chunk, r'title="(发布于 [^"]+)"')
        item['tags'] = _title_attr(chunk, r'title="(写法标签[^"]+)"')
    return item


def parse_articles(page):
    """长文榜解析。"""
    return _extract_items(page, 'article')


def parse_posts(page):
    """推文榜解析。"""
    return _extract_items(page, 'post')


def is_junk(text, kind='post'):
    """没营养的：纯表情、单字、纯广告。

    野哥 2026-12-03：md 不占地方，能留就留，只删明显没营养的。
    长文榜的东西基本都是干货，门槛放低。
    """
    t = (text or '').strip()
    if kind == 'article':
        return len(t) < 6          # 长文只要有标题就留
    if len(t) < 15:                # 推文太短的才判水
        return True
    for pat in JUNK_PATTERNS:
        if re.match(pat, t, re.I):
            return True
    return False


def safe_name(s, n=60):
    return re.sub(r'[\\/:*?"<>|]', '-', (s or '').strip())[:n]


def _find_md_by_id(pid):
    """在 OUT_DIR 下按 ID 找已存在的 md（任何作者文件夹）。"""
    if not os.path.isdir(OUT_DIR):
        return None
    for d in os.listdir(OUT_DIR):
        dp = os.path.join(OUT_DIR, d)
        if not os.path.isdir(dp):
            continue
        for f in os.listdir(dp):
            if f.endswith('.md') and pid in f:
                return os.path.join(dp, f)
    return None


def _save_quote_md(qp, xlib=None, opener=None):
    """把被转发的原帖单独存一份 md（放 创意工坊 <作者> 文件夹，按 ID 去重）。

    若正文只是个 t.co 短链（X 长文），把它展开成真实链接放进 md。
    """
    handle = qp.get('handle') or 'unknown'
    pid = qp.get('id')
    if not pid:
        return None
    folder = os.path.join(OUT_DIR, '创意工坊 %s' % handle)
    os.makedirs(folder, exist_ok=True)

    text = (qp.get('text') or '').strip()
    created = qp.get('created') or ''
    likes = qp.get('likes', 0)
    rts = qp.get('rts', 0)

    # 纯短链 → 展开
    is_link_only = bool(re.fullmatch(r'(https://t\.co/\S+\s*)+', text))
    real_links = []
    if is_link_only and xlib is not None:
        for u in re.findall(r'https://t\.co/\S+', text):
            try:
                real_links.append(xlib.resolve_tco(u))
            except Exception:
                real_links.append(u)

    lines = [
        '# @%s · %s' % (handle, pid),
        '',
        '- 原帖：https://x.com/%s/status/%s' % (handle, pid),
        '- 作者：@%s' % handle,
        '- 来源：X创意工坊 · 被转发帖（单独存档）',
    ]
    if created:
        lines.append('- 时间：%s' % created)
    lines.append('- 数据快照：❤%s　↪%s' % (likes, rts))
    lines += ['', '---', '']

    if is_link_only:
        lines.append('> 这条被转发的帖子本体是一篇 X 长文（正文页要登录才渲染），')
        lines.append('> 点下面的链接看全文：')
        lines.append('')
        for u in (real_links or [text]):
            lines.append('- %s' % u)
    else:
        lines.append(text)

    # 文件名：能取到正文就用正文开头，取不到就用「被转发」+ 作者
    if is_link_only:
        label = '被转发长文'
    else:
        label = safe_name(text[:30], 30) if text else '被转发'
    fname = '↪%s %s.md' % (label, pid)
    path = os.path.join(folder, fname)
    io.open(path, 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    return path


def _append_quote_block(r, qp, xlib=None):
    """在主帖 md 末尾追加引用块（和旧 X 收集同格式）。"""
    path = None
    for d in (os.listdir(OUT_DIR) if os.path.isdir(OUT_DIR) else []):
        dp = os.path.join(OUT_DIR, d)
        if not os.path.isdir(dp):
            continue
        for f in os.listdir(dp):
            if f.endswith('.md') and r['id'] in f:
                path = os.path.join(dp, f)
                break
        if path:
            break
    if not path:
        return

    txt = io.open(path, encoding='utf-8').read()
    if '## 引用的帖子' in txt:
        return

    handle = qp.get('handle') or 'unknown'
    qid = qp.get('id')
    text = (qp.get('text') or '').strip()

    # 时间转北京时间
    when = qp.get('created') or ''
    if when and xlib is not None:
        try:
            when = xlib.bj(when)
        except Exception:
            pass

    body = '\n'.join('> ' + l if l.strip() else '>' for l in text.splitlines())

    block = [
        '',
        '---',
        '',
        '## 引用的帖子',
        '',
        '> **@%s** · ❤%s ↪%s · %s' % (handle, qp.get('likes', 0), qp.get('rts', 0), qid),
        '> 时间：%s' % when,
        '> https://x.com/%s/status/%s' % (handle, qid),
        '>',
        body,
        '',
    ]
    io.open(path, 'a', encoding='utf-8').write('\n'.join(block))


def save_md(kind, item, src_label):
    """存一个 md。kind: article / post

    同 ID 只保留一份：如果该 ID 已有 md 且新标题更好，替换旧的；否则跳过。
    """
    handle = item['handle']
    folder = os.path.join(OUT_DIR, '创意工坊 %s' % handle)
    os.makedirs(folder, exist_ok=True)

    pid = item['id']
    # 找该 ID 已存在的文件
    existing = None
    for f in os.listdir(folder):
        if f.endswith('.md') and pid in f:
            existing = os.path.join(folder, f)
            break

    if kind == 'article':
        title = item.get('title') or '(无标题)'
        lines = [
            '# %s' % title,
            '',
            '- 原帖：%s' % item['url'],
            '- 作者：@%s' % handle,
            '- 来源：X创意工坊 · %s' % src_label,
        ]
        if item.get('metric'):
            lines.append('- 指标：%s' % item['metric'])
        if item.get('when'):
            lines.append('- 时间：%s' % item['when'])
        if item.get('tags'):
            lines.append('- 标签：%s' % item['tags'])
        lines += ['', '---', '',
                  '> 长文正文在 X 原帖里，点上面链接看。创意工坊只给标题和指标。']
        fname = '❤%s %s.md' % (safe_name(title, 40), item['id'])
    else:
        body = item.get('text') or '(无正文)'
        lines = [
            '# @%s' % handle,
            '',
            '- 原帖：%s' % item['url'],
            '- 来源：X创意工坊 · %s' % src_label,
        ]
        for k, label in (('views', '曝光'), ('delta', '增量'), ('mult', '倍数'),
                         ('when', '时间'), ('tags', '写法')):
            if item.get(k):
                lines.append('- %s：%s' % (label, item[k]))
        lines += ['', '---', '', body]
        fname = '↪%s %s.md' % (safe_name(body[:30], 30), item['id'])

    path = os.path.join(folder, fname)

    # 同 ID 只留一份：新文件名更「好」（标题不是噪音、更长）才替换
    if existing and existing != path:
        BAD = re.compile(r'(转发 \+ 引用 \d+|^❤收藏 \d+|^❤浏览 \d+)')
        old_bad = bool(BAD.search(os.path.basename(existing)))
        new_bad = bool(BAD.search(os.path.basename(fname)))
        if old_bad and not new_bad:
            os.remove(existing)          # 旧的是噪音，换成新的
        elif new_bad:
            return existing              # 新的是噪音，保留旧的
        else:
            os.remove(existing)          # 都正常，用新的（榜单信息更全）

    io.open(path, 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    return path


class XWorkmind(Source):
    id = "b38"
    name = "X 创意工坊榜单"
    category = "X"
    freq = "1d"
    runs_on = "local"          # cookie 不进 GitHub
    needs_login = True
    cross_source_dedup = False
    raw_lang = "zh"
    platform = "x"

    def fetch(self, cfg=None, seen=None):
        cookie = load_cookie()
        if not cookie:
            return [], ["cookie 里没找到 xworkmind 的登录项"]

        # 已存过的帖子 ID
        seen_ids = set()
        if os.path.exists(DEDUP_FILE):
            seen_ids = {l.strip() for l in io.open(DEDUP_FILE, encoding='utf-8')
                        if l.strip().isdigit()}

        collected = {}     # id -> (kind, item, src_label)
        failed = []

        for kind, urls in (('article', URLS_ARTICLES), ('post', URLS_POSTS)):
            for label, url in urls:
                try:
                    page = fetch(url, cookie)
                    rows = parse_articles(page) if kind == 'article' else parse_posts(page)
                    new = 0
                    for r in rows:
                        if r['id'] in collected:
                            continue
                        collected[r['id']] = (kind, r, label)
                        new += 1
                    print('    [b38] %-16s 解析 %3d 条，新增 %3d' % (label, len(rows), new),
                          flush=True)
                except Exception as e:
                    msg = '%s: %s' % (label, str(e)[:80])
                    failed.append(msg)
                    print('    [b38] %s 失败 %s' % (label, msg), flush=True)
                time.sleep(DELAY)

        if not collected:
            return [], failed or ["一个榜单都没抓到"]

        # 落盘
        items = []
        written = 0
        junk = 0
        for pid, (kind, r, label) in collected.items():
            if pid in seen_ids:
                continue
            content = r.get('title') if kind == 'article' else r.get('text')
            if is_junk(content, kind):
                junk += 1
                continue
            path = save_md(kind, r, label)
            written += 1
            items.append(self.item(
                title=('[%s](%s)' % (r.get('title') or r['url'], r['url'])),
                url=r['url'],
                author='@%s' % r['handle'],
                published=r.get('when', ''),
                tags=[label, kind],
                summary='%s · %s' % (label, r.get('metric') or r.get('views') or ''),
                extra={'post_id': pid, 'platform': 'x',
                       'kind': kind, 'handle': r['handle'],
                       'md_path': path},
            ))

        print('    [b38] 去重后 %d 条 → 落盘 %d 条（水贴 %d、已存过 %d）'
              % (len(collected), written, junk, len(collected) - written - junk),
              flush=True)

        # ---------- 转发/引用帖：被转发的内容也单独存一份 md ----------
        try:
            self._harvest_quotes(collected, seen_ids)
        except Exception as e:
            failed.append('引用帖抓取失败: %s' % str(e)[:80])
            print('    [b38] 引用帖抓取失败 %s' % str(e)[:80], flush=True)

        return items, failed

    def _harvest_quotes(self, collected, seen_ids):
        """对带「引用帖」标签的帖子，回 X 拿被引用的原帖，单独存一份 md。

        野哥 2026-12-03：很多人发的就是几个感叹词 + 转发内容，
        有营养的是被转发的那个，所以被转发帖要独立成 md、独立去重。
        """
        # 只挑标签里带「引用帖」的推文
        targets = []
        for pid, (kind, r, label) in collected.items():
            if kind != 'post':
                continue
            tags = r.get('tags') or ''
            if '引用帖' not in tags:
                continue
            targets.append((pid, r))
        if not targets:
            print('    [b38] 本轮没有引用帖', flush=True)
            return

        print('    [b38] 引用帖 %d 条 → 回 X 取被转发内容' % len(targets), flush=True)

        # 用 X 大号 cookie 调 TweetDetail
        import importlib.util
        xlib_path = r"F:\Program Files\DS Harness Timing Space\_xlib.py"
        if not os.path.exists(xlib_path):
            print('    [b38] X 库不见了：%s（可能是挪位置）' % xlib_path, flush=True)
            return
        spec = importlib.util.spec_from_file_location('_xlib', xlib_path)
        xlib = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(xlib)

        xck = r"F:\Program Files\DS Harness Space\Cookies 账号信息\x.com_cookies.大号.txt"
        if not os.path.exists(xck):
            print('    [b38] X 登录态不见了：%s（可能是挪位置）' % xck, flush=True)
            return
        opener, ct0 = xlib.build_op(xck)

        ok = miss = 0
        for pid, r in targets:
            try:
                p = xlib.get_tweet_by_id(pid, opener, ct0)
            except Exception:
                miss += 1
                continue
            if not p:
                miss += 1
                continue
            qid = p.get('quoted_id')
            qres = p.get('quoted_result')
            if not qid:
                miss += 1
                continue
            qp = xlib.parse_tweet(qres) if qres else None
            if not qp:
                # 退一步：单独查被引用帖
                try:
                    qp = xlib.get_tweet_by_id(qid, opener, ct0)
                except Exception:
                    qp = None
            if not qp:
                miss += 1
                continue

            # 被引用帖：独立 md（按 ID 去重）
            existed = _find_md_by_id(qid)
            if not existed:
                qpath = _save_quote_md(qp, xlib=xlib, opener=opener)
                if qpath:
                    ok += 1
            # 主帖 md 里补引用块
            _append_quote_block(r, qp, xlib=xlib)
            time.sleep(0.8)

        print('    [b38] 被转发帖 → 新存 %d 份、跳过/失败 %d' % (ok, miss), flush=True)
