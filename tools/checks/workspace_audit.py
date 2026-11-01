"""Check the local layout, README links, and the boundaries of publishing triggers.

Usage: uv run python tools/checks/workspace_audit.py [--json] [--self-test]
This complements doc_audit's API/semantic checks.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def readme_errors(path: Path) -> list[str]:
    text = path.read_text(encoding='utf-8')
    # 260925：本仓库的 github.com 链接解禁（发版已恢复，README 的 Releases 入口是正版引导，
    # issue 260925_语义偏差裁决与修正）；继续禁的只剩旧披露站 fuhehe12.github.io——
    # 那是冻结期的临时公开面，README 不该再往那里引。
    disclosure = re.compile(r'https?://fuhehe12\.github\.io', re.I)
    errors = [f'Disclosure link remains in {path}' for _ in disclosure.finditer(text)]
    for href in re.findall(r'\[[^\]]*\]\(([^)]+)\)', text):
        href = href.strip('<>').split('#')[0]
        if not href or re.match(r'[a-z]+:', href, re.I):
            continue
        target = (path.parent / href).resolve()
        if not target.exists():
            errors.append(f'Broken readme link: {path}: {href}')
    return errors


def audit() -> dict:
    errors: list[str] = []
    # CLAUDE.md 不进公开仓库（私有账本管），worktree 里没有它，不列入。
    # guides/、manual/、site/ 是 main（0.4）的目录，rewrite-0.5 的 docs/ 不含它们。
    required = ['README.md', 'CHANGELOG.md', 'docs/README.md',
                'docs/操作/开发与验证.md', 'docs/操作/发布与恢复.md', 'docs/操作/维护记录.md',
                'docs/使用/0.5快速上手.md', 'docs/使用/0.5Agent使用.md', 'tools/checks/data/feature-index.json',
                'tools/checks/doc_audit.py', 'src/legacy_resources/AI_USAGE.md']
    errors.extend(f'Required current file missing: {name}' for name in required if not (ROOT / name).is_file())
    # public/ 是重构前的旧披露快照，260925 整个删除（issue 260925_public清空与界面导览挪位）。
    # local/ 是旧的临时目录，260925 删除并由 tmp/ 取代（issue 260925_local清理与定位）。
    # docs/ 260925 按「需求 → 设计 → 开发 → 使用」分层，旧的三个目录不许回来（issue 260925_docs按流程分层重构）。
    # rewrite-0.5 的 docs/ 260927 改成和网页导航一致的 需求/设计/开发/测试/参考/使用（issue 260927_文档目录按层对齐）。
    retired = ['public', 'local', 'docs/development', 'docs/usage', 'docs/product', 'docs/reference', 'docs/1-requirements', 'docs/2-design', 'docs/3-development', 'docs/4-usage', 'docs/功能', 'docs/product-manual.html', 'handbook', 'research',
               'qa', 'README.zh.md', 'README.ja.md', '.github/workflows/pages.yml', 'docs/开发',
               'docs/使用/AI_USAGE.md', 'docs/使用/API契约.md', 'docs/使用/界面导览.md']
    errors.extend(f'Retired maintenance path still exists: {name}' for name in retired if (ROOT / name).exists())
    errors.extend(f'Test still mixed into runtime source: {p.name}' for p in (ROOT / 'src').glob('*selftest.py'))
    readmes = [ROOT / 'README.md']
    for folder in ('docs', 'tools', 'tests'):
        readmes.extend((ROOT / folder).rglob('README*.md'))
    for p in readmes:
        if p.is_file():
            errors.extend(readme_errors(p))
    # 260908：发版恢复启用，所以 `push: tags:` 与 `contents: write` 不再是错误——
    # 它们正是发 Release 需要的。仍然禁止的三件事，各自防一个具体的坑：
    #   · `pages: write` —— 部署 Pages 会改动线上网站，那不是发版工作流该做的事
    #   · `schedule:`    —— 无人值守的定时任务会在没人看的时候改动对外产物
    #   · `push: branches:` —— 每次提交都发布，等于取消「验证通过再发」这道人工闸门
    # 260925：验证清单只在 tools/checks/verify_all.py 维护，发版工作流只调它、不再逐条列自测
    # （以前两处各列一份，曾经漏登；issue 260925_一条命令跑全部检查与清理uv缓存）。
    release = ROOT / '.github/workflows/release.yml'
    if release.is_file():
        text = release.read_text(encoding='utf-8')
        if 'tools/checks/verify_all.py' not in text:
            errors.append('release.yml does not run tools/checks/verify_all.py')
        # 只看会执行的行：文件头的历史注释里提到过老路径 src/proxy_selftest.py
        if re.search(r'^[^#\n]*_selftest\.(py|js)', text, re.M):
            errors.append('release.yml lists self-tests directly; register them in verify_all.py instead')
    for p in (ROOT / '.github/workflows').glob('*.yml'):
        text = p.read_text(encoding='utf-8')
        if 'pages: write' in text:
            errors.append(f'Pages deployment capability remains: {p.name}')
        if re.search(r'^\s*schedule:', text, re.M):
            errors.append(f'Unattended scheduled trigger remains: {p.name}')
        rows = text.splitlines()
        for n, row in enumerate(rows):
            if not re.match(r'^\s*push:\s*$', row):
                continue
            # push: 下面紧跟的几行就是它的触发范围，看有没有 branches:
            if any(re.match(r'^\s*branches:', x) for x in rows[n + 1:n + 6]):
                errors.append(f'Publishes on every branch push (release should be tag-gated): {p.name}')
    return {'ok': not errors, 'errors': errors, 'readmes_checked': len(readmes),
            'scope': 'Current local layout and README links; no runtime semantic claims.'}


def self_test() -> None:
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        (folder / 'ok.md').write_text('x', encoding='utf-8')
        p = folder / 'README.md'
        p.write_text('[a](ok.md) [b](https://example.com) [c](#top)', encoding='utf-8')
        assert not readme_errors(p)
        p.write_text('[a](missing.md)', encoding='utf-8')
        assert any('Broken' in e for e in readme_errors(p))
        p.write_text('see https://fuhehe12.github.io/x', encoding='utf-8')
        assert any('Disclosure' in e for e in readme_errors(p))
    print('workspace_audit: 3 readme cases passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    else:
        result = audit()
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
              '\n'.join(result['errors']) if result['errors'] else 'Workspace checks passed')
        raise SystemExit(0 if result['ok'] else 1)
