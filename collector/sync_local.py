#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""把云端仓里的采集结果全部拉回本地（野哥要看的落地动作）。

云端 → 本地：
  1) out/daily_json/<源>.json → Agent 收集\<来源名>\<源>_YYYY-MM-DD.md（一源一文件夹，铁律5）
  2) state/seen_items.json     → collector/state/seen_items.json（台账）
  3) out/001.md                → Agent 收集\a01 linux.do 云资源版\linux.do资源收集-001.md（合并，按链接判重）

幂等：同一条链接不重复写；每天一个 md，重复同步会覆盖当天文件。

用法：
  python sync_local.py              # 全部同步
  python sync_local.py --pull-ledger  # 只拉台账
"""
import base64
import datetime
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # 让 core 可导入

from core.watermark import read_watermark, append_watermark  # 新增：通用水位线模块

TOKEN_FILE = r'F:\Program Files\DS Harness Space\测试薅羊毛 26-11-07\Token.txt'
COLLECT_ROOT = r'E:\Google Drive\Agent 收集'
LOCAL_001 = os.path.join(COLLECT_ROOT, 'a01 linux.do 云资源版', 'linux.do资源收集-001.md')
REPO = 'moke5200/WEB'


def token():
    t = io.open(TOKEN_FILE, encoding='utf-8').read().strip()
    return t.split('=')[-1].strip() if '=' in t else t

# 同步水位线文件（JSON 格式，保持兼容）
WATERMARK = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         'state', 'sync_watermark.json')

# 文件夹名别名：改用 config/doc_sources.py 的文档驱动方案（野哥 2026-12-03 定）
# 文档里改编号 → 文件夹名和落盘路径自动跟着改，旧夹自动迁移
try:
    from config.doc_sources import load_sources as _load_doc_sources, resolve_folder as _resolve_folder
    _DOC_SOURCES = None
except Exception:
    _load_doc_sources = None
    _resolve_folder = None
    _DOC_SOURCES = None


def doc_sources():
    """惰性加载文档源清单（失败则返回空，不影响同步其他源）。"""
    global _DOC_SOURCES
    if _DOC_SOURCES is None and _load_doc_sources:
        try:
            _DOC_SOURCES = {s['id']: s for s in _load_doc_sources()}
        except Exception as e:
            print('  [警告] 读源清单文档失败：%s' % str(e)[:100])
            _DOC_SOURCES = {}
    return _DOC_SOURCES or {}


def fetch_remote_file(path, repo=REPO):
    h = {'Authorization': 'Bearer ' + token(),
         'Accept': 'application/vnd.github+json', 'User-Agent': 'dsh-sync'}
    url = 'https://api.github.com/repos/%s/contents/%s' % (repo, path)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=40) as r:
            d = json.loads(r.read().decode())
        return base64.b64decode(d['content']).decode('utf-8')
    except urllib.error.HTTPError as e:
        if e.code != 404:
            print('  拉 %s 失败：%s %s' % (path, e.code, e.read().decode()[:120]))
        return ''


def list_remote_dir(path, repo=REPO):
    h = {'Authorization': 'Bearer ' + token(),
         'Accept': 'application/vnd.github+json', 'User-Agent': 'dsh-sync'}
    url = 'https://api.github.com/repos/%s/contents/%s' % (repo, path)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=40) as r:
            return json.loads(r.read().decode())
    except Exception:
        return []


def pull_ledger():
    """拉云端台账，与本地台账【合并】（不能覆盖：本地有 B站/X 等云端没有的记录）。"""
    remote = fetch_remote_file('state/seen_items.json')
    if not remote:
        print('  云端没台账，跳过')
        return 0
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state', 'seen_items.json')

    # 读云端
    try:
        rj = json.loads(remote)
        remote_items = rj.get('items') or {}
    except Exception:
        print('  云端台账解析失败，跳过')
        return 0

    # 读本地
    local_items = {}
    if os.path.exists(p):
        try:
            lj = json.load(io.open(p, encoding='utf-8'))
            local_items = lj.get('items') or {}
        except Exception:
            local_items = {}

    before = len(local_items)
    # 合并：本地优先（本地有 B站/X 等云端不存在的记录，不能被冲掉）
    merged = dict(remote_items)
    merged.update(local_items)

    out = {'updated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
           'items': merged}
    io.open(p, 'w', encoding='utf-8').write(
        json.dumps(out, ensure_ascii=False, indent=1))

    added = len(merged) - before
    print('  台账合并：云端 %d + 本地 %d → 共 %d 条（本地净增 %d）'
          % (len(remote_items), before, len(merged), added))
    return len(merged)


def pull_ledger_only():
    return pull_ledger()


def check_rules_changed():
    """检查规则文档是否有变更，返回变更的文档列表。"""
    cache = load_md5_cache()
    changed = []
    rule_files = [RULE_INDEX] + [os.path.join(RULES_DIR, f)
                                 for f in os.listdir(RULES_DIR) if f.endswith('.md')]
    for path in rule_files:
        if os.path.exists(path):
            m = file_md5(path)
            if cache.get(path) != m:
                changed.append(path)
    return changed


def update_md5_cache(changed):
    cache = load_md5_cache()
    for path in changed:
        cache[path] = file_md5(path)
    save_md5_cache(cache)


# 增量同步：对比本地已存在的今天文件，只下载有变化的源
def get_local_stats():
    """读取本地已落地的各源条数（用于增量对比）。"""
    stats = {}
    root = COLLECT_ROOT
    today = datetime.datetime.now().strftime('%Y-%m-%d')
    if os.path.exists(root):
        for d in os.listdir(root):
            fp = os.path.join(root, d, '%s_%s.md' % ('', today))
        # 简单实现：扫描所有目录下的 *_today.md
        for d in os.listdir(root):
            dpath = os.path.join(root, d)
            if not os.path.isdir(dpath):
                continue
            for f in os.listdir(dpath):
                if f.endswith('_' + today + '.md'):
                    m = re.match(r'([a-z]\d+)', f)
                    if m:
                        sid = m.group(1)
                        p = os.path.join(dpath, f)
                        try:
                            txt = io.open(p, encoding='utf-8').read()
                            mm = re.search(r'条数：(\d+)', txt)
                            stats[sid] = int(mm.group(1)) if mm else 0
                        except Exception:
                            stats[sid] = -1
    return stats


def item_to_md(it):
    """一条 Item → md 段落。英文源在本地落盘时补翻译（云端 IP 翻不了）。"""
    title = it.get('title') or '无标题'
    summary = it.get('summary') or ''
    tags = it.get('tags') or []
    # 云端没翻成的，本地补翻
    if '未翻译' in tags:
        try:
            from core import translate as tr
            zh_t = tr.to_zh(title)
            zh_s = tr.to_zh(summary) if summary else ''
            if zh_t:
                title = zh_t
            if zh_s:
                summary = zh_s
            if zh_t or zh_s:
                tags = [x for x in tags if x != '未翻译'] + ['已翻译(本地)']
        except Exception as e:
            print('    翻译失败：%s' % str(e)[:60])

    lines = ['## ' + title, '']
    if summary:
        lines += [summary, '']
    meta = []
    if it.get('author'):
        meta.append('作者：' + it['author'])
    if it.get('published'):
        meta.append('时间：' + it['published'])
    if meta:
        lines += [' · '.join(meta), '']
    if it.get('url'):
        lines += ['链接：[%s](%s)' % (it['url'], it['url']), '']
    for m in it.get('media') or []:
        if isinstance(m, dict):
            kind = str(m.get('type') or m.get('kind') or '').strip()
            u = m.get('url', '')
            if kind == 'photo':
                lines.append('![图片](%s)' % u)
            else:
                lines.append('%s：%s' % (kind or '图片', u))
        elif isinstance(m, (list, tuple)) and len(m) >= 2:
            kind, u = str(m[0]), m[1]
            if kind == 'photo':
                lines.append('![图片](%s)' % u)
            else:
                lines.append('%s：%s' % (kind, u))
    if any(str(x).startswith(('图片：', '![')) for x in lines):
        lines.append('')
    if tags:
        lines += ['标签：' + '、'.join(tags), '']
    return '\n'.join(lines)


def pull_sources():
    """拉所有源的 JSON，按一源一文件夹落地。"""
    files = [x for x in list_remote_dir('out/daily_json') if x.get('name', '').endswith('.json')]
    if not files:
        print('  云端没有源 JSON')
        return 0
    today = datetime.datetime.now().strftime('%Y-%m-%d')
    total = 0
    for f in files:
        sid = f['name'][:-5]
        txt = fetch_remote_file('out/daily_json/' + f['name'])
        if not txt:
            continue
        try:
            j = json.loads(txt)
        except Exception:
            continue
        items = j.get('items') or []
        src_name = j.get('name') or sid

        # 文件夹名：优先用文档里的编号+源名（改编号自动跟着变），并自动迁移旧夹
        doc = doc_sources().get(sid)
        if doc and _resolve_folder:
            outdir = _resolve_folder(sid, doc['name'], COLLECT_ROOT)
        elif doc:
            outdir = os.path.join(COLLECT_ROOT,
                                  re.sub(r'[\\/:*?"<>|]', '-', ('%s %s' % (sid, doc['name'])))[:60])
        else:
            # 文档里没这个源（可能已被删）→ 跳过，不落盘
            print('  %-4s %-24s 文档里已无此源，跳过落盘' % (sid, src_name))
            continue

        os.makedirs(outdir, exist_ok=True)
        folder_name = os.path.basename(outdir)
        outfile = os.path.join(outdir, '%s_%s.md' % (sid, today))
        head = ('# %s · %s\n\n> 源：%s ｜ 抓取：%s ｜ 条数：%d\n\n---\n\n'
                % (src_name, today, sid, j.get('fetched_at', ''), len(items)))
        # smzdm 走表格：每行 4 个，每个格子一个商品（标题可点、图片可见、价格标签）
        if sid == 'a03':
            body = smzdm_table(items)
        else:
            body = '\n\n'.join(item_to_md(it) for it in items)
        io.open(outfile, 'w', encoding='utf-8').write(head + body + '\n')
        print('  %-4s %-24s %3d 条 → %s\\%s' % (sid, src_name, len(items), folder_name, os.path.basename(outfile)))
        total += len(items)
    return total


def smzdm_table(items, per_row=4):
    """smzdm 商品表格（HTML 版，野哥 2026-12-06 定稿）。

    格式要求：
      · <table style="width:100%; table-layout:fixed;"> 一排 4 个商品
      · td 固定：<td style="width:25%; vertical-align:top;">…</td>
      · 格子内顺序：图 → 标题(加粗+链原帖) → 价格 → 标签，用 <br> 隔开
      · 没图就不放 <img>，不编图不留空位
      · 最后一行不满 4 个补空 td 凑满
      · 特殊字符 HTML 转义
    """
    import html as _html

    def esc(s):
        return _html.escape(str(s or ''), quote=True)

    def cell_of(it):
        # 标题：云端格式 "[标题文字](url)"，剥出文字和链接
        raw_title = (it.get('title') or '').strip()
        title_text, link = raw_title, (it.get('url') or '')
        tm = re.match(r'^\[(.+)\]\((.+)\)$', raw_title)
        if tm:
            title_text, link = tm.group(1), (tm.group(2) or link)

        summary = (it.get('summary') or '').strip()
        tags = it.get('tags') or []
        tag_str = '、'.join(str(t) for t in tags[:2]) if tags else ''

        img = ''
        for m in (it.get('media') or []):
            if isinstance(m, (list, tuple)) and len(m) >= 2:
                if m[0] == 'photo':
                    img = m[1]
                    break
            elif isinstance(m, dict):
                if str(m.get('type') or m.get('kind') or '') == 'photo':
                    img = m.get('url', '')
                    break

        parts = []
        if img:
            parts.append('<img src="%s" style="width:100%%;">' % esc(img))
        parts.append('<b><a href="%s">%s</a></b>' % (esc(link), esc(title_text)))
        if summary:
            parts.append(esc(summary))
        if tag_str:
            parts.append('标签：%s' % esc(tag_str))
        return ('<td style="width:25%%; vertical-align:top;">%s</td>'
                % '<br>'.join(parts))

    cells = [cell_of(it) for it in items]
    empty_td = '<td style="width:25%; vertical-align:top;"></td>'

    lines = ['<table style="width:100%; table-layout:fixed;">']
    for i in range(0, len(cells), per_row):
        row_cells = cells[i:i + per_row]
        while len(row_cells) < per_row:
            row_cells.append(empty_td)
        lines.append('<tr>')
        lines.extend(row_cells)
        lines.append('</tr>')
    lines.append('</table>')
    return '\n'.join(lines) + '\n'


def parse_entries(text):
    text = (text or '').replace('\r\n', '\n').replace('\r', '\n')
    out = []
    pat = (r'【标题】[^\n]*\n链接：([^\n]+)\n'
           r'(?:(?!【标题】)[^\n]*\n)*?'
           r'发帖人：[^\n]*\n发帖时间：[^\n]*\n收集时间：[^\n]*')
    for m in re.finditer(pat, text):
        out.append((m.group(1).strip(), m.group(0)))
    return out


def _to_local_format(block):
    """把云端【标题】旧格式块转成本地新格式行。

    云端格式：
        【标题】标题文字
        链接：https://linux.do/t/topic/123
        发帖人：xxx
        发帖时间：xxx
        收集时间：xxx

    本地新格式（08 细则第九节）：
        - [标题](原帖链接)（[夸克](网盘链接)）
      网盘链接优先从「链接：」里取；如果没有网盘链接，只写标题链原帖。
    """
    import re as _re
    m = _re.search(r'【标题】(.+)', block)
    if not m:
        return ''
    title = m.group(1).strip()
    lm = _re.search(r'链接：(\S+)', block)
    link = lm.group(1).strip() if lm else ''

    # 标题里如果已经是 markdown 链接，先剥出纯文字 + 记下里面的链接
    topic_from_title = ''
    tm = _re.match(r'\[(.+)\]\((.+)\)$', title)
    if tm:
        title = tm.group(1)
        inner = tm.group(2)
        if 'linux.do/t/topic/' in inner:
            topic_from_title = inner
        elif not link:
            link = inner
    PAN = _re.compile(r'https?://pan\.(?:quark\.cn|baidu\.com|aliyundrive|alipan|'
                      r'123pan|123684|ctfile|weiyun|lanzou|115|189)')
    DISK = [('quark', '夸克'), ('baidu', '百度'), ('aliyundrive', '阿里'),
            ('alipan', '阿里'), ('123pan', '123'), ('123684', '123'),
            ('ctfile', '城通'), ('weiyun', '微云'), ('lanzou', '蓝奏'),
            ('115', '115'), ('189', '天翼')]

    def label(u):
        for k, lab in DISK:
            if k in u:
                return lab
        return '网盘'

    pan = link if PAN.match(link) else ''

    # 没有网盘链接 → 按野哥 2026-12-06 定的口径，不落盘
    if not pan:
        return ''

    # 标题链网盘，括号里只写网盘名（文本标记，不做链接）
    head = '- [%s](%s)' % (title, pan) if pan else '- %s' % title
    return head + '（%s）' % label(pan)


def pull_001():
    remote = fetch_remote_file('out/001.md')
    if not remote:
        return 0
    r_entries = parse_entries(remote)
    local = io.open(LOCAL_001, encoding='utf-8').read() if os.path.exists(LOCAL_001) else ''
    l_links = {ln for ln, _ in parse_entries(local)}
    # 本地新格式的帖子 ID 也要算进去重
    for tid in re.findall(r'linux\.do/t/topic/(\d+)', local):
        l_links.add('https://linux.do/t/topic/' + tid)
    new = [(ln, b) for ln, b in r_entries if ln not in l_links]
    if not new:
        print('  001.md 无新条目')
        return 0

    # 本地已有的条目行（含网盘链接的整行），用于二次去重
    existing_lines = set()
    existing_pans = set()
    for l in local.splitlines():
        if l.startswith('- '):
            existing_lines.add(l.strip())
            for u in re.findall(r'https?://pan\.[^)\s]+', l):
                existing_pans.add(u.rstrip('）)'))

    # 转换 + 二次去重（同一条目或同一个网盘链接不重复加）
    conv = []
    skipped = 0
    dup = 0
    for ln, b in new:
        line = _to_local_format(b)
        if not line:
            skipped += 1
            continue
        pans = [u.rstrip('）)') for u in re.findall(r'https?://pan\.[^)\s]+', line)]
        if line.strip() in existing_lines or (pans and pans[0] in existing_pans):
            dup += 1
            continue
        conv.append(line)
        existing_lines.add(line.strip())
        if pans:
            existing_pans.add(pans[0])

    if skipped:
        print('  001.md 跳过 %d 条（帖子里没有网盘链接）' % skipped)
    if dup:
        print('  001.md 跳过 %d 条（本地已有）' % dup)
    if not conv:
        print('  001.md 无可用新条目')
        return 0

    # 插入位置：说明块（> 开头）之后、正文之前
    lines = local.split('\n')
    wm_line = lines[0] if lines and lines[0].startswith('水位线：') else ''
    rest = lines[1:] if wm_line else lines

    # 找到说明块结束的位置（连续的 > 行）
    insert_at = 0
    for i, l in enumerate(rest):
        if l.startswith('>'):
            insert_at = i + 1
    # 跳过说明块后的空行
    while insert_at < len(rest) and not rest[insert_at].strip():
        insert_at += 1

    head_part = rest[:insert_at]
    tail_part = rest[insert_at:]
    # 去掉尾部残留的空行，避免堆积
    while head_part and not head_part[-1].strip():
        head_part.pop()

    wm = '水位线：最后收集时间 %s，本次同步 %d 条' % (
        datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), len(conv))

    out_lines = []
    if wm:
        out_lines.append(wm)
        out_lines.append('')
    out_lines.extend(head_part)
    out_lines.append('')
    out_lines.extend(conv)
    if tail_part:
        out_lines.append('')
        out_lines.extend(tail_part)

    io.open(LOCAL_001, 'w', encoding='utf-8').write(
        '\n'.join(out_lines).rstrip('\n') + '\n')
    print('  001.md 新增 %d 条（已转本地新格式）' % len(conv))
    return len(conv)


def load_watermark():
    try:
        return json.load(io.open(WATERMARK, encoding='utf-8'))
    except Exception:
        return {}


def save_watermark(wm):
    os.makedirs(os.path.dirname(WATERMARK), exist_ok=True)
    wm['last_sync'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    json.dump(wm, io.open(WATERMARK, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1, sort_keys=True)


def main():
    print('=== 同步云端 → 本地 ===')
    # 启动自检：关键文件在不在
    try:
        from core import preflight
        _ok, _probs = preflight.check_all()
        preflight.report(_probs)
    except Exception as _e:
        print('[自检] 跳过（%s）' % str(_e)[:60])
    prev = load_watermark()
    print('上次同步：%s' % prev.get('last_sync', '（首次）'))

    print('[1/3] 台账')
    pull_ledger()

    print('[2/3] 各源产物（一源一文件夹）')
    n = pull_sources()

    print('[3/3] 001.md')
    n001 = pull_001()

    # 记水位线：各源条数 + 001条数，供下轮对比是否有新数据
    src_stats = {}
    for f in (list_remote_dir('out/daily_json') or []):
        if f.get('name', '').endswith('.json'):
            j = safe_load('out/daily_json/' + f['name'])
            src_stats[f['name'][:-5]] = len(j.get('items') or [])
    wm = {
        'last_sync': '',
        'sources': src_stats,
        'total_items': n,
        'md001_new': n001,
        'prev_sync': prev.get('last_sync', ''),
    }
    save_watermark(wm)
    print('水位线已记 → %s' % WATERMARK)
    print('完成：各源共 %d 条已落地，001 新增 %d 条' % (n, n001))


def safe_load(path):
    txt = fetch_remote_file(path)
    if not txt:
        return {}
    try:
        return json.loads(txt)
    except Exception:
        return {}


if __name__ == '__main__':
    main()