"""Negative fixtures for current documentation contracts; no product service starts."""
from pathlib import Path
import tempfile

import doc_audit as audit
import doc_audit_support as support


def run():
    with tempfile.TemporaryDirectory(prefix="ccwa-doc-audit-") as temporary:
        root = Path(temporary)
        assert audit.document_errors(root)
        for relative in audit.REQUIRED_DOCS:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            markers = audit.CONTENT_MARKERS.get(relative, ())
            path.write_text("# 标题\n\n## 操作\n" + " ".join(markers) + "\n\n## 结果\n实际操作。\n", encoding="utf-8")
        assert not audit.document_errors(root)
        assert not (root / "CLAUDE.md").exists()
        assert not (root.parent / "planning").exists()
        guide = root / "docs/操作/开发与验证.md"
        original = guide.read_text(encoding="utf-8")
        guide.write_text("# 跳转\n正文已迁移。\n", encoding="utf-8")
        assert audit.document_errors(root)
        guide.write_text(original, encoding="utf-8")
        stale = root / "docs/使用/API契约.md"
        stale.write_text("# 过期契约\n", encoding="utf-8")
        assert audit.document_errors(root)
        stale.unlink()
        texts = {"docs/README.md": "[ok](操作/开发与验证.md#操作) [bad](操作/不存在.md)\n"}
        assert len(audit.link_errors(texts, root)) == 1
        texts = {"docs/README.md": "[bad](操作/开发与验证.md#不存在)"}
        assert audit.link_errors(texts, root)
        for href in ("../nonexistent.md", "../../secret.md", "../planning/docs/不存在.md",
                     "../planning/docs/../private.md"):
            assert audit.link_errors({"README.md": f"[bad]({href})"}, root), href
        assert not audit.link_errors({"README.md": "[planning](../planning/docs/AI_文件体系.md)"}, root)
        assert not audit.link_errors({"docs/README.md": "[planning](../../planning/docs/1_概念设计/概念设计.md)"}, root)
        assert audit.link_errors({"README.md": "[旧入口](../planning/docs/总览.md)"}, root)
        assert not audit.link_errors({"README.md": "[release](https://example.com/releases)"}, root)
        assert audit.path_errors({"a.md": "`tools/不存在.py`"}, root)
        assert audit.command_path_errors({"a.md": "uv run python tools/missing.py"}, root)
        assert audit.command_path_errors({"a.md": "uv run pyinstaller missing.spec"}, root)
        assert audit._check_guide_refs({"a.md": "开发约定「旧规则」"}, {"旧规则"})
        assert audit._check_guide_refs({"a.md": "开发与验证「错误标题」"}, {"正确标题"})
        assert not audit._check_guide_refs({"a.md": "开发与验证「正确标题」"}, {"正确标题"})
        changelog = root / "CHANGELOG.md"
        changelog.write_text("## 未发布\n\n- 完整的一句话。\n", encoding="utf-8")
        assert not support._changelog_style([changelog])
        changelog.write_text("## 未发布\n\n- 被机械\n  折行的正文。\n", encoding="utf-8")
        assert support._changelog_style([changelog])
        notes = root / "RELEASE_NOTES.md"
        history = root / "CHANGELOG-history.md"
        history.write_text("## v0.1.0\n", encoding="utf-8")
        changelog.write_text("## v0.2.0\n", encoding="utf-8")
        notes.write_text("<!--\ntag: v0.1.0\n-->\n## 中文\n## English\n## 日本語\n", encoding="utf-8")
        assert support._changelog_layout(changelog, history, notes)
        notes.write_text(notes.read_text(encoding="utf-8").replace("v0.1.0", "v0.2.0"), encoding="utf-8")
        assert not support._changelog_layout(changelog, history, notes)
        import copy
        valid_spec = {name: {"datas": ["docs/README.md"], "hidden": [], "version_res": True}
                      for name in ("build.spec", "build-mac.spec")}
        assert not audit.spec_errors(valid_spec, root)
        missing_payload = copy.deepcopy(valid_spec)
        missing_payload["build.spec"]["datas"] = ["docs/missing.md"]
        assert any("打包资源不存在" in error for error in audit.spec_errors(missing_payload, root))
        missing_version = copy.deepcopy(valid_spec)
        missing_version["build-mac.spec"]["version_res"] = False
        assert any("版本资源" in error for error in audit.spec_errors(missing_version, root))
        assert audit.spec_errors({"build.spec": valid_spec["build.spec"]}, root)
    facts, routes, parser = audit.registry_facts()
    valid = {"usage.md": "\n".join(("GET /api/ai-guide", "GET /api/steps?limit=5",
             "GET /api/steps/STEP_ID?max_bytes=16384", "GET /api/steps/{id}?max_bytes=16384",
             "uv run python src/main.py query steps.list --limit 5",
             "uv run python src/main.py query steps.list --param limit=5",
             "uv run python src/main.py query steps.get --id STEP_ID",
             "uv run python src/main.py query steps.get --param id=STEP_ID",
             "uv run python src/main.py query sessions.list --client-session-id CLIENT_SESSION_ID"))}
    assert not audit.interface_errors(valid, facts, routes, parser)
    for path in ("/api/ui/config", "/api/ui/lines"):
        assert ("GET", path) in routes and ("POST", path) in routes
        assert routes["GET", path].method == "GET" and routes["POST", path].method == "POST"
        assert not audit.interface_errors({"api.md": f"GET {path}\nPOST {path}"}, facts, routes, parser)
        assert audit.interface_errors({"api.md": f"PUT {path}"}, facts, routes, parser)
    for text in ("GET /api/does-not-exist", "DELETE /api/ai-guide",
                 "GET /api/steps?invented=yes", "`steps.invented`",
                 "GET /api/steps?limit=bananas", "GET /api/steps?limit=0",
                 "GET /api/steps?limit=5&limit=7", "GET /api/steps?kind=invented",
                 "GET /api/steps/", "GET /api/steps?limit=", "GET /api/steps?limit",
                 "uv run python src/main.py query steps.invented",
                 "uv run python src/main.py query steps.list --invented 1",
                 "uv run python src/main.py query steps.list --param invented=yes",
                 "uv run python src/main.py query steps.list --param limit=bananas",
                 "uv run python src/main.py query steps.list --param limit",
                 "uv run python src/main.py query steps.list --limit bananas",
                 "uv run python src/main.py query steps.list --limit 501",
                 "uv run python src/main.py query steps.list --limit 1 --limit 2",
                 "uv run python src/main.py query steps.list --kind invented",
                 "uv run python src/main.py query steps.get",
                 "uv run python src/main.py query steps.get --param id=",
                 "uv run python src/main.py query steps.part --id STEP_ID",
                 "uv run python src/main.py help steps.invented --json",
                 "uv run python src/main.py invoke steps.list"):
        assert audit.interface_errors({"bad.md": text}, facts, routes, parser), text
    assert "src/_version.py" in support._git_ignored(["src/_version.py", "src/main.py"])
    assert "src/main.py" not in support._git_ignored(["src/_version.py", "src/main.py"])
    assert len(support._spec_facts()) == 2
    print("文档自测通过：完整性、独立检出、旧版排除、链接/章节、脚本、当前接口/CLI、发布记录与生成路径。")
