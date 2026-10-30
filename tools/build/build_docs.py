"""默认编译程序使用与开发说明到 build/docs/；--planning-root 显式合并工作区材料到 build/workspace-docs/。

运行：.venv/Scripts/python.exe tools/build/build_docs.py

- 页面顺序和分组写在下面的 NAV 里；docs/ 里新增的 .md 没进 NAV 时会报出来，免得漏编。
- Markdown 在浏览器里用 src/static 里打包好的 marked 渲染、DOMPurify 过滤，不新增 Python 依赖。
- 文档之间的 .md 链接改成 .html；docs/assets/ 原样复制；Mermaid 联网时从 CDN 加载，加载不到就显示原文。
"""
from pathlib import Path
import argparse
import html
import shutil
import sys

from docs_sources import archived_reports, collect, navigation, remap_text

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / 'src' / 'static'
LEGACY_GROUP = '旧版参考（0.4.43）'

# (分组名, [(相对 docs 的路径, 导航里显示的名字), ...])；路径写 None 的一项是组里的小标题
NAV = [
    ('从这里开始', [('总览.md', '总览'), ('README.md', '文档导读')]),
    ('需求（功能台账）', [
        ('需求/底座_录制与存储.md', '底座：录制与存储'),
        ('需求/协议解析.md', '第一层：协议解析'),
        ('需求/Agent时序.md', '第二层：Agent 时序'),
        ('需求/处理工具.md', '第三层：处理工具'),
        ('需求/客户端接入与软件自身.md', '客户端接入与软件自身'),
        ('需求/整体要求.md', '整体要求'),
        ('需求/Agent问题清单.md', 'Agent 问题清单'),
    ]),
    ('设计', [
        (None, '架构'),
        ('设计/架构总览.md', '架构总览'),
        ('设计/旧代码分析.md', '旧代码分析'),
        ('设计/工程与实施.md', '工程与实施'),
        (None, '后端'),
        ('设计/接入.md', '接入'),
        ('设计/录制与存储.md', '录制与存储'),
        ('设计/协议解析.md', '协议解析'),
        ('设计/Agent时序.md', 'Agent 时序'),
        ('设计/查询与处理工具.md', '查询与处理工具'),
        (None, '前端'),
        ('设计/界面规格.md', '界面规格'),
        ('设计/前端实现.md', '前端实现'),
        (None, '对外接口'),
        ('设计/Agent接口梳理.md', 'Agent 接口梳理'),
        ('设计/公共接口.md', '公共接口'),
    ]),
    ('开发约定', [
        (None, '通用'),
        ('开发/开发约定.md', '开发约定（入口）'),
        ('开发/改动流程与文档.md', '改动流程与文档'),
        ('开发/验证与测试.md', '验证与测试'),
        (None, '后端'),
        ('开发/客户端配置安全.md', '客户端配置安全'),
        ('开发/录制与存储.md', '录制与存储'),
        ('开发/协议解析与外部事实.md', '协议解析与外部事实'),
        ('开发/时序划分.md', '时序划分'),
        ('开发/给AI的输出.md', '给 AI 的输出'),
        (None, '前端'),
        ('开发/界面.md', '界面'),
        (None, '打包发布'),
        ('开发/自更新与打包.md', '自更新与打包'),
        ('开发/发版.md', '发版'),
    ]),
    ('测试', [('测试/测试计划.md', '测试计划')]),
    ('参考', [
        ('参考/三种协议对比.md', '三种协议对比'),
        ('参考/协议方言与客户端接线调研.md', '协议方言与客户端接线'),
        ('参考/Claude_Code的请求种类.md', 'Claude Code 的请求种类'),
    ]),
    ('使用（0.5）', [
        ('使用/0.5快速上手.md', '快速上手'),
        ('使用/0.5Agent使用.md', 'Agent 使用'),
    ]),
    (LEGACY_GROUP, [
        ('使用/AI_USAGE.md', 'AI_USAGE'),
        ('使用/API契约.md', 'API 契约'),
        ('使用/界面导览.md', '界面导览'),
    ]),
]

CSS = r"""
:root{--bg:#F9F9F7;--panel:#FFFFFF;--line:#E0E0E0;--text:#1E1E1E;--muted:#757575;--faint:#9E9E9E;--accent:#4A8C5C;--accent-bg:#D4E4D8;--code:#F2F2EE}
*{box-sizing:border-box}
html{scroll-padding-top:16px}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.75 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:#2F6E8F;text-decoration:none}a:hover{text-decoration:underline}
.layout{display:grid;grid-template-columns:260px minmax(0,1fr) 220px;min-height:100vh}
nav.side{border-right:1px solid var(--line);padding:20px 16px;position:sticky;top:0;height:100vh;overflow:auto;background:#F4F4F1}
nav.side .brand{font-weight:600;font-size:15px;margin:0 0 4px}
nav.side .sub{font-size:12px;color:var(--faint);margin-bottom:16px}
nav.side h4,nav.side summary{font-size:13px;color:var(--text);font-weight:600;margin:20px 0 6px;letter-spacing:.5px}
nav.side summary{cursor:pointer;border-radius:4px}
nav.side summary:focus-visible{outline:2px solid var(--accent);outline-offset:4px}
nav.side h5{font-size:12px;color:var(--muted);font-weight:500;margin:10px 0 2px 10px}
nav.side a{display:block;padding:4px 10px;border-radius:6px;color:var(--text);font-size:14px}
nav.side a:hover{background:#EAEAE5;text-decoration:none}
nav.side a.on{background:var(--accent-bg);color:#1E1E1E;font-weight:600}
main{padding:32px 48px 80px;max-width:1000px;min-width:0;width:100%;margin:0 auto;overflow-wrap:anywhere}
.mobile-nav{display:none}
aside.toc{position:sticky;top:0;height:100vh;overflow:auto;padding:32px 16px 32px 0;font-size:13px}
aside.toc .t{color:var(--faint);font-size:12px;font-weight:600;margin-bottom:8px}
aside.toc a{display:block;color:var(--muted);padding:2px 0 2px 8px;border-left:2px solid var(--line)}
aside.toc a.h3{padding-left:20px;font-size:12px}
aside.toc a.on{color:var(--accent);border-left-color:var(--accent)}
h1{font-size:28px;line-height:1.3;margin:0 0 20px}
h2{font-size:21px;margin:40px 0 12px;padding-bottom:6px;border-bottom:1px solid var(--line)}
h3{font-size:17px;margin:28px 0 8px}
h4{font-size:15px;margin:20px 0 6px}
blockquote{margin:0 0 20px;padding:10px 16px;background:var(--panel);border-left:3px solid var(--accent);color:#444;border-radius:0 6px 6px 0}
blockquote p{margin:6px 0}
code{font:13px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;background:var(--code);padding:1px 5px;border-radius:4px}
pre{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px;overflow:auto}
pre code{background:none;padding:0;font-size:12.5px}
.tw{overflow-x:auto;margin:12px 0 18px}
table{border-collapse:collapse;width:100%;font-size:14px;background:var(--panel)}
th,td{border:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
th{background:#F0F0EC;font-weight:600;white-space:nowrap}
img{max-width:100%;height:auto;display:block;margin:16px auto;border-radius:6px}
img[src$='.svg']{width:100%;max-width:880px}
.figure-link{display:block;color:var(--muted);font-size:12px;text-align:center}.figure-link img{margin-bottom:4px}
ul,ol{padding-left:1.4em}li{margin:3px 0}
hr{border:0;border-top:1px solid var(--line);margin:28px 0}
.pager{display:flex;justify-content:space-between;gap:16px;margin-top:56px;padding-top:16px;border-top:1px solid var(--line);font-size:14px}
.src{font-size:12px;color:var(--faint);margin-top:8px}
.mermaid{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px;text-align:center}
@media (max-width:1200px){.layout{grid-template-columns:240px minmax(0,1fr)}aside.toc{display:none}}
@media (max-width:760px){.layout{display:block}nav.side{position:static;height:auto}main{padding:20px}.mobile-nav{display:block;width:100%;border:0;border-bottom:1px solid var(--line);padding:14px 20px;background:var(--panel);color:var(--text);font:inherit;text-align:left}body.js nav.side{display:none}body.js.nav-open nav.side{display:block}}
"""

JS = r"""
(function(){
  document.body.classList.add('js');
  const navButton = document.querySelector('.mobile-nav');
  navButton.addEventListener('click', () => {
    const open = document.body.classList.toggle('nav-open');
    navButton.setAttribute('aria-expanded', String(open));
    navButton.textContent = open ? '收起文档目录' : '展开文档目录';
  });
  const raw = document.getElementById('src').textContent;
  const md = raw.replace(/^---\n[\s\S]*?\n---\n/, '');
  const box = document.getElementById('doc');
  box.innerHTML = DOMPurify.sanitize(marked.parse(md), {ADD_ATTR:['target']});
  // 标题编号：和 GitHub 的写法一致，保留中文
  const used = {};
  const slug = t => t.trim().toLowerCase().replace(/[^\p{L}\p{N}_\s-]/gu,'').replace(/\s/g,'-');
  const toc = document.getElementById('toc');
  box.querySelectorAll('h1,h2,h3,h4').forEach(h => {
    let s = slug(h.textContent); if (used[s] !== undefined) { used[s]++; s += '-' + used[s]; } else used[s] = 0;
    h.id = s;
    if (h.tagName === 'H2' || h.tagName === 'H3') {
      const a = document.createElement('a'); a.href = '#' + s; a.textContent = h.textContent;
      a.className = h.tagName.toLowerCase(); toc.appendChild(a);
    }
  });
  // 文档之间的 .md 链接改成 .html
  box.querySelectorAll('a[href]').forEach(a => {
    const h = a.getAttribute('href');
    if (/^[a-z]+:/i.test(h) || h.startsWith('#')) return;
    a.setAttribute('href', h.replace(/\.md(#|$)/, '.html$1'));
  });
  // 表格包一层，窄屏能横向滚动
  box.querySelectorAll('td').forEach(td => { if (/^[A-Z]{1,5}-\d{1,3}$/.test(td.textContent.trim())) td.style.whiteSpace = 'nowrap'; });
  box.querySelectorAll('table').forEach(t => { const w = document.createElement('div'); w.className = 'tw'; t.replaceWith(w); w.appendChild(t); });
  // 窄屏也能打开可缩放的原尺寸配图。
  box.querySelectorAll('img[src$=".svg"]').forEach(img => {
    if (img.closest('a')) return;
    const a = document.createElement('a'); a.href = img.getAttribute('src');
    a.className = 'figure-link'; a.target = '_blank'; a.rel = 'noopener';
    a.setAttribute('aria-label', (img.alt || '配图') + '：打开原图');
    img.replaceWith(a); a.appendChild(img); a.append('打开原图');
  });
  // Mermaid：联网才画，画不了就留原文
  const ms = box.querySelectorAll('pre code.language-mermaid');
  if (ms.length) {
    ms.forEach(c => { const d = document.createElement('div'); d.className = 'mermaid'; d.textContent = c.textContent; d.dataset.src = c.textContent; c.parentElement.replaceWith(d); });
    const s = document.createElement('script');
    s.src = 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js';
    s.onload = () => { mermaid.initialize({startOnLoad:false, theme:'neutral'}); mermaid.run({querySelector:'.mermaid'}); };
    s.onerror = () => document.querySelectorAll('.mermaid').forEach(d => { const p = document.createElement('pre'); p.textContent = d.dataset.src; d.replaceWith(p); });
    document.head.appendChild(s);
  }
  // 当前小节高亮
  const links = [...toc.querySelectorAll('a')];
  const hs = links.map(a => document.getElementById(decodeURIComponent(a.hash.slice(1))));
  const onScroll = () => { let i = 0; hs.forEach((h, k) => { if (h && h.getBoundingClientRect().top < 120) i = k; }); links.forEach((a, k) => a.classList.toggle('on', k === i)); };
  document.addEventListener('scroll', onScroll, {passive:true}); onScroll();
  if (location.hash) { const t = document.getElementById(decodeURIComponent(location.hash.slice(1))); if (t) t.scrollIntoView(); }
})();
"""


def page(rel: str, title: str, text: str, prev, nxt, navigation_items=None, source_label=None) -> str:
    depth = rel.count('/')
    up = '../' * depth
    nav = ['<div class="brand">CC Wire Analyzer</div><div class="sub">0.5.x 文档 · rewrite-0.5 分支</div>']
    for group, items in (NAV if navigation_items is None else navigation_items):
        if group == LEGACY_GROUP:
            opened = ' open' if any(r == rel for r, _ in items) else ''
            nav.append(f'<details class="legacy-nav"{opened}><summary>{html.escape(group)}</summary>')
        else:
            nav.append(f'<h4>{html.escape(group)}</h4>')
        for r, name in items:
            if r is None:
                nav.append(f'<h5>{html.escape(name)}</h5>')
                continue
            cls = ' class="on"' if r == rel else ''
            nav.append(f'<a{cls} href="{up}{html.escape(r[:-3])}.html">{html.escape(name)}</a>')
        if group == LEGACY_GROUP:
            nav.append('</details>')
    pager = '<div class="pager"><span>'
    if prev:
        pager += f'← <a href="{up}{html.escape(prev[0][:-3])}.html">{html.escape(prev[1])}</a>'
    pager += '</span><span>'
    if nxt:
        pager += f'<a href="{up}{html.escape(nxt[0][:-3])}.html">{html.escape(nxt[1])}</a> →'
    pager += '</span></div>'
    # 源文本放进 script，结束标签要拆开，免得提前闭合
    payload = text.replace('</script', '<\\/script')
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} · CC Wire Analyzer 文档</title>
<link rel="stylesheet" href="{up}_site/docs.css"></head>
<body><button class="mobile-nav" aria-expanded="false" aria-controls="doc-nav">展开文档目录</button><div class="layout">
<nav class="side" id="doc-nav">{''.join(nav)}</nav>
<main><article id="doc"></article><div class="src">源文件：{html.escape(source_label or ("docs/" + rel))}</div>{pager}</main>
<aside class="toc"><div class="t">本页目录</div><div id="toc"></div></aside>
</div>
<script type="text/markdown" id="src">{payload}</script>
<script src="{up}_site/marked.min.js"></script><script src="{up}_site/purify.min.js"></script>
<script src="{up}_site/docs.js"></script>
</body></html>
"""


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--planning-root', type=Path, help='明确指定 planning，生成完整工作区阅读站')
    args = parser.parse_args()
    try:
        build(args.planning_root)
    except (OSError, ValueError) as exc:
        sys.exit(f'文档构建失败：{exc}')


def build(planning_root: Path | None = None):
    pages, assets = collect(ROOT, planning_root)
    nav = navigation(NAV, planning_root is not None)
    listed = [r for _, items in nav for r, _ in items if r]
    missing = sorted(set(pages) - set(listed))
    gone = [r for r in listed if r not in pages]
    if gone or missing:
        raise ValueError(f'导航缺正文：{gone}；正文未列入导航：{missing}')
    output = ROOT / 'build' / ('workspace-docs' if planning_root is not None else 'docs')
    # Only the chosen fixed output can be replaced; all source objects stay read-only.
    if output.is_symlink() or output.resolve() != ROOT.resolve() / 'build' / output.name:
        raise ValueError('拒绝清理被重定向到外部的文档输出目录')
    if output.exists():
        shutil.rmtree(output)
    (output / '_site').mkdir(parents=True)
    (output / '_site/docs.css').write_text(CSS, encoding='utf-8')
    (output / '_site/docs.js').write_text(JS, encoding='utf-8')
    for name in ('marked.min.js', 'purify.min.js'):
        shutil.copy2(STATIC / name, output / '_site' / name)
    mappings = {path.resolve(): rel for rel, path in {**pages, **assets}.items()}
    for rel, source in assets.items():
        destination = output / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix.lower() == '.html':
            destination.write_text(remap_text(source.read_text(encoding='utf-8'), source, rel, mappings), encoding='utf-8')
        else:
            shutil.copy2(source, destination)
    legacy = [r for group, items in nav if group == LEGACY_GROUP for r, _ in items if r]
    current = [r for r in listed if r not in legacy]
    for rel in listed:
        sequence = legacy if rel in legacy else current
        i = sequence.index(rel)
        source = pages[rel]
        archived = archived_reports(planning_root) if planning_root is not None and rel == 'README.md' else None
        text = remap_text(source.read_text(encoding='utf-8'), source, rel, mappings, archived)
        title = next((line[2:].strip() for line in text.splitlines() if line.startswith('# ')), rel)
        prev = (sequence[i - 1], title_of(sequence[i - 1], nav)) if i else None
        nxt = (sequence[i + 1], title_of(sequence[i + 1], nav)) if i + 1 < len(sequence) else None
        destination = output / (rel[:-3] + '.html')
        destination.parent.mkdir(parents=True, exist_ok=True)
        owner = 'program' if source.is_relative_to(ROOT) else 'planning'
        destination.write_text(page(rel, title, text, prev, nxt, nav, owner + '/docs/' + rel), encoding='utf-8')
    first = listed[0][:-3] + '.html'
    (output / 'index.html').write_text(
        f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url={first}">'
        f'<a href="{first}">打开文档</a>', encoding='utf-8')
    scope = '完整工作区阅读站' if planning_root is not None else '程序使用与开发说明（未读取规划材料）'
    print(f'{scope}：已生成 {len(listed)} 页，{output / "index.html"}')
    if planning_root is not None:
        print('历史范围：两篇已归档报告仅在文档导读显示工作区位置，不收录报告正文。')


def title_of(rel: str, nav=None) -> str:
    return next(name for _, items in (NAV if nav is None else nav) for r, name in items if r == rel)


if __name__ == '__main__':
    main()
