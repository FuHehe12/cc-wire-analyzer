"""APP-03 / APP-04：0.5 新包的静态架构门禁；不导入被检查模块。

检查 src/main.py 与 src/ccwa/**/*.py：500 行上限、文件头功能编号、
绝对导入与层白名单、旧包身份、可见的动态导入/服务定位及导入期危险调用。
AST 无法证明任意函数的副作用，也不解析运行时构造的命令；导入无 IO 的
完整证明由隔离进程守卫负责。后续层尚未创建不报错，未登记的新层会失败。

    python tools/checks/architecture_audit.py [--self-test] [--json]
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import re
import subprocess
import sys
import tempfile
import tokenize
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
FEATURE = re.compile(r"^##\s+((?:REC|PRO|SEQ|TOOL|CON|APP|NFR)-\d+)\b", re.M)
# 设计依据：架构总览「代码怎么分」及工程与实施。这里只定义静态导入边，
# query -> launch 的调用必须由 app 注入，不以反向 import 获取服务。
ALLOWED = {
    "core": {"core"},
    "store": {"core", "store"},
    "proxy": {"core", "store", "proxy"},
    "protocol": {"core", "store", "protocol"},
    "timeline": {"core", "store", "protocol", "timeline"},
    "analysis": {"core", "store", "protocol", "timeline", "analysis"},
    "launch": {"core", "proxy", "launch"},
    "query": {"core", "store", "protocol", "timeline", "analysis", "query"},
    "entry": {"core", "app", "query"},
    "package": {"core"},
    "main": {"entry"},
}
LAYERS = {"core", "app", "launch", "proxy", "store", "protocol", "timeline", "analysis", "query"}
ALLOWED["app"] = LAYERS.copy()
HTTP = {"aiohttp", "flask", "werkzeug", "fastapi", "starlette", "django", "tornado",
        "quart", "sanic", "bottle", "falcon", "httpx", "requests", "uvicorn", "hypercorn"}
DYNAMIC = {"__import__", "builtins.__import__", "eval", "exec", "builtins.eval", "builtins.exec",
           "importlib.import_module", "importlib.util.spec_from_file_location",
           "importlib.util.module_from_spec", "importlib.machinery.SourceFileLoader",
           "runpy.run_path", "runpy.run_module"}
LOCATOR = {"services", "servicecontainer", "servicelocator", "serviceregistry",
           "servicemap", "globalservices", "container", "locator"}
LOCATOR_CALLS = {"get_service", "get_services", "resolve_service", "get_container", "service_locator"}
SIDE_EFFECTS = {"open", "builtins.open", "io.open", "os.getenv", "os.putenv", "os.chdir", "os.getcwd",
                "os.mkdir", "os.makedirs", "os.remove", "os.unlink", "os.rename", "os.replace",
                "os.system", "os.startfile", "sqlite3.connect", "socket.socket", "socket.create_connection",
                "threading.Thread", "multiprocessing.Process", "asyncio.run", "asyncio.create_task",
                "atexit.register", "signal.signal", "aiohttp.web.run_app", "httpx.Client", "httpx.AsyncClient"}
PATH_IO = {"home", "cwd", "resolve", "absolute", "open", "read_text", "read_bytes", "write_text",
           "write_bytes", "mkdir", "unlink", "rename", "replace", "touch", "exists", "is_file", "is_dir"}
LAUNCH = {"subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call",
          "subprocess.check_output", "os.system", "os.execl", "os.execv", "os.execve", "os.spawnv"}


def layer_of(relative: str) -> str | None:
    parts = PurePosixPath(relative).parts
    if parts == ("src", "main.py"):
        return "main"
    if parts == ("src", "ccwa", "__init__.py"):
        return "package"
    if parts == ("src", "ccwa", "entry.py"):
        return "entry"
    return parts[2] if len(parts) >= 4 and parts[:2] == ("src", "ccwa") and parts[2] in LAYERS else None


def is_locator(name: str) -> bool:
    return re.sub(r"[^a-z]", "", name.rsplit(".", 1)[-1].lower()) in LOCATOR


def main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.Compare) or len(node.ops) != 1 or not isinstance(node.ops[0], ast.Eq):
        return False
    left, right = node.left, node.comparators[0]
    return ((isinstance(left, ast.Name) and left.id == "__name__" and isinstance(right, ast.Constant) and right.value == "__main__")
            or (isinstance(right, ast.Name) and right.id == "__name__" and isinstance(left, ast.Constant) and left.value == "__main__"))


class Inspector(ast.NodeVisitor):
    def __init__(self, path: str, layer: str, tree: ast.Module, legacy: set[str]):
        self.path, self.layer, self.legacy = path, layer, legacy
        self.errors: list[dict] = []
        self.aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.aliases[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                for alias in node.names:
                    self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def fail(self, node, code: str, message: str):
        item = {"path": self.path, "line": getattr(node, "lineno", 1), "code": code, "message": message}
        if item not in self.errors:
            self.errors.append(item)

    def name(self, node) -> str:
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return f"{self.name(node.value)}.{node.attr}"
        if isinstance(node, ast.Call):
            return self.name(node.func)
        return ""

    def check_import(self, node, name: str):
        root = name.split(".")[0]
        if name in DYNAMIC:
            self.fail(node, "dynamic_import", f"禁止取得动态导入/执行函数 {name}")
        if root == "src":
            self.fail(node, "package_identity", "禁止 src.* 身份导入；新包只使用 ccwa.*")
        elif root in self.legacy:
            self.fail(node, "legacy_import", f"新包不能导入旧模块 {root}，依赖应显式迁移或注入")
        elif self.layer in {"core", "store"} and root in HTTP:
            self.fail(node, "http_dependency", f"{self.layer} 不得依赖 HTTP 框架/客户端 {root}")
        if root != "ccwa":
            return
        parts = name.split(".")
        target = parts[1] if len(parts) > 1 else "package"
        if target not in LAYERS | {"entry"}:
            self.fail(node, "unknown_dependency", f"导入必须指向已登记层，不能由 ccwa 根动态取服务：{name}")
        elif target not in ALLOWED[self.layer]:
            self.fail(node, "dependency", f"禁止 {self.layer} -> {target}；允许：{', '.join(sorted(ALLOWED[self.layer]))}")

    def visit_Import(self, node):
        for alias in node.names:
            self.check_import(node, alias.name)

    def visit_ImportFrom(self, node):
        if node.level:
            self.fail(node, "relative_import", "新包统一使用 ccwa.* 绝对导入，不用相对导入")
        for alias in node.names:
            if alias.name == "*":
                self.fail(node, "wildcard_import", "星号导入无法确定公开依赖，请逐项导入")
            self.check_import(node, f"{node.module}.{alias.name}" if node.module else alias.name)

    def visit_If(self, node):
        if self.layer != "main" and main_guard(node.test):
            self.fail(node, "package_script", "包内模块不得作为脚本入口，使用 src/main.py")
        self.generic_visit(node)

    def visit_Call(self, node):
        name = self.name(node.func)
        leaf = name.rsplit(".", 1)[-1]
        if name in DYNAMIC:
            self.fail(node, "dynamic_import", f"禁止动态导入/执行 {name}；依赖需要静态可核对")
        if name in {"globals", "locals", "builtins.globals", "builtins.locals"} or leaf in LOCATOR_CALLS:
            self.fail(node, "service_locator", f"禁止动态服务定位 {name}，由 app 显式注入")
        if isinstance(node.func, ast.Attribute) and leaf in {"get", "resolve", "lookup", "get_service"} and is_locator(self.name(node.func.value)):
            self.fail(node, "service_locator", "服务不能按名称从容器查询，使用具名注入接口")
        if name in {"getattr", "builtins.getattr"} and node.args:
            owner = self.name(node.args[0])
            if is_locator(owner) or owner.startswith(("ccwa.", "src.")):
                self.fail(node, "service_locator", "不能通过反射取得服务或内部模块")
        if name in LAUNCH:
            strings = [n.value.replace("\\", "/") for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            if any(re.search(r"(?:^|/)ccwa/.*\.py\b", s) for s in strings) or ("-m" in strings and any(s.startswith("ccwa") for s in strings)):
                self.fail(node, "package_script", "不能启动 ccwa 包内脚本，子进程也必须走 src/main.py")
        if name.startswith("sys.path."):
            self.fail(node, "package_identity", "新模块不得修改 sys.path；只由入口目录和测试引导提供 src")
        self.generic_visit(node)

    def visit_Attribute(self, node):
        name = self.name(node)
        if name.startswith("ccwa."):
            self.check_import(node, name)
        if name in DYNAMIC:
            self.fail(node, "dynamic_import", f"禁止取得动态导入/执行函数 {name}")
        if name == "sys.modules" or name == "sys.path":
            if isinstance(node.ctx, ast.Store) or name == "sys.modules":
                self.fail(node, "package_identity", "禁止通过 sys.modules/sys.path 建立第二包身份或反射服务")
        self.generic_visit(node)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and self.name(node) in DYNAMIC:
            self.fail(node, "dynamic_import", f"禁止取得动态导入/执行函数 {self.name(node)}")

    def visit_Subscript(self, node):
        name = self.name(node.value)
        if name == "sys.modules":
            self.fail(node, "package_identity", "禁止通过 sys.modules 取得或写入包身份")
        if is_locator(name):
            self.fail(node, "service_locator", "服务不能通过容器下标定位，使用具名注入接口")
        if name == "sys.path" and isinstance(node.ctx, ast.Store):
            self.fail(node, "package_identity", "新模块不得修改 sys.path")
        self.generic_visit(node)


class ImportEffects(ast.NodeVisitor):
    """只扫描导入会执行的语法位置和已知危险调用，不推断任意函数实现。"""
    def __init__(self, inspector: Inspector):
        self.inspector, self.in_class = inspector, False

    def visit_FunctionDef(self, node):
        annotations = [a.annotation for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
                                              node.args.vararg, node.args.kwarg] if a is not None]
        for part in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults, *annotations, node.returns]:
            if part is not None:
                self.visit(part)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        for part in [*node.args.defaults, *node.args.kw_defaults]:
            if part is not None:
                self.visit(part)

    def visit_ClassDef(self, node):
        before, self.in_class = self.in_class, True
        self.generic_visit(node)
        self.in_class = before

    def visit_If(self, node):
        if self.inspector.layer == "main" and main_guard(node.test):
            for part in node.orelse:
                self.visit(part)
        else:
            self.generic_visit(node)

    def visit_Assign(self, node):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not self.in_class and any(isinstance(n, ast.Name) and is_locator(n.id) for t in targets for n in ast.walk(t)):
            self.inspector.fail(node, "global_services", "模块级服务容器/单例不可作为隐式服务入口，请在 build_services 内构造并注入")
        self.generic_visit(node)

    visit_AnnAssign = visit_Assign

    def visit_Attribute(self, node):
        if self.inspector.name(node) == "os.environ":
            self.inspector.fail(node, "import_effect", "导入时不能访问环境变量；由入口显式读取配置")
        self.generic_visit(node)

    def visit_Name(self, node):
        if self.inspector.name(node) == "os.environ" and isinstance(node.ctx, ast.Load):
            self.inspector.fail(node, "import_effect", "导入时不能访问环境变量")

    def visit_Call(self, node):
        name = self.inspector.name(node.func)
        leaf = name.rsplit(".", 1)[-1]
        path_io = name.startswith(("pathlib.Path.", "pathlib.PurePath.")) and leaf in PATH_IO
        if name in SIDE_EFFECTS or name in LAUNCH or path_io or leaf in {"start", "serve", "build_services"}:
            self.inspector.fail(node, "import_effect", f"导入期可见危险调用 {name}；移入显式生命周期")
        self.generic_visit(node)


def check_source(path: str, source: str, features: set[str], legacy: set[str]) -> list[dict]:
    errors = []
    def fail(code, message, line=1):
        errors.append({"path": path, "line": line, "code": code, "message": message})
    layer = layer_of(path)
    if path.startswith("src/ccwa/") and PurePosixPath(path).name == "_version.py":
        fail("version_source", "版本只由 src/_version.py 生成，不在 ccwa 下建立第二份")
    if not layer:
        fail("unknown_layer", "模块不在登记层/薄入口中；先更新架构边界，不以目录豁免跳过")
    lines = source.splitlines()
    if len(lines) > 500:
        fail("file_size", f"文件 {len(lines)} 行，超过 500 行；按职责拆分")
    try:
        comments = [t for t in tokenize.generate_tokens(io.StringIO(source).readline)
                    if t.type == tokenize.COMMENT and re.match(r"#\s*feature_ids\s*:", t.string)]
        if len(comments) != 1 or comments[0].start[0] > 10:
            fail("feature_header", "文件前 10 行必须有且仅有一个 # feature_ids: APP-03, APP-04 注释")
        else:
            ids = [part.strip() for part in comments[0].string.split(":", 1)[1].split(",")]
            if not ids or len(ids) != len(set(ids)) or any(value not in features for value in ids):
                fail("feature_ids", f"功能编号重复、为空或不在台账：{', '.join(ids)}", comments[0].start[0])
        tree = ast.parse(source, filename=path)
    except (SyntaxError, tokenize.TokenError, IndentationError) as exc:
        fail("syntax", f"无法解析 Python：{exc}")
        return errors
    if layer:
        inspector = Inspector(path, layer, tree, legacy)
        inspector.visit(tree)
        ImportEffects(inspector).visit(tree)
        errors.extend(inspector.errors)
    return errors


def audit(root: Path) -> dict:
    root = root.resolve()
    ledgers = list((root / "docs/需求").glob("*.md"))
    features = set().union(*(set(FEATURE.findall(p.read_text(encoding="utf-8"))) for p in ledgers))
    if not features:
        raise ValueError("功能台账为空或标题格式改变，不能跳过 feature_ids 检查")
    required = [root / "src/main.py", root / "src/ccwa/__init__.py", root / "src/ccwa/entry.py"]
    errors = [{"path": p.relative_to(root).as_posix(), "line": 1, "code": "missing_entry", "message": "A0 新入口缺失"}
              for p in required if not p.is_file()]
    files = sorted(set((root / "src/ccwa").rglob("*.py")) | {p for p in required if p.is_file()})
    legacy = {p.stem for p in (root / "src").glob("*.py")} - {"__init__", "main", "_version"}
    for path in files:
        relative = path.relative_to(root).as_posix()
        if not path.resolve().is_relative_to(root):
            errors.append({"path": relative, "line": 1, "code": "source_escape", "message": "新模块指向仓库外，不能绕过扫描"})
        else:
            errors.extend(check_source(relative, path.read_text(encoding="utf-8-sig"), features, legacy))
    return {"ok": not errors, "files": len(files), "features": len(features), "errors": errors}


def self_test() -> None:
    header, features = "# feature_ids: APP-03, APP-04\n", {"APP-03", "APP-04"}
    cases = [
        ("合法公共类型", "core/types.py", "from dataclasses import dataclass\n@dataclass(frozen=True)\nclass ID:\n    value: str\n", None),
        ("合法组装导入", "app/factory.py", "from ccwa.query.registry import Registry\ndef build_services(config):\n    return Registry()\n", None),
        ("显式生命周期 IO", "app/config.py", "from pathlib import Path\nimport os\ndef load():\n    return Path(os.getenv('HOME')).read_text()\n", None),
        ("显式注入非定位器", "query/handler.py", "def run(services):\n    return services.store.read()\n", None),
        ("合法同层导入", "core/types.py", "from ccwa.core.errors import Error\n", None),
        ("反向依赖", "store/db.py", "from ccwa.query.registry import Registry\n", "dependency"),
        ("反向取 app", "query/handler.py", "import ccwa.app.factory as factory\n", "dependency"),
        ("已加载包属性反向取 app", "core/types.py", "import ccwa.core\ndef f():\n    return ccwa.app.factory\n", "dependency"),
        ("query 不导入 launch", "query/action.py", "from ccwa.launch.service import Service\n", "dependency"),
        ("相对导入", "core/types.py", "from .errors import Error\n", "relative_import"),
        ("双包身份", "core/types.py", "import src.ccwa.core.errors\n", "package_identity"),
        ("from src 双身份", "app/factory.py", "from src import ccwa\n", "package_identity"),
        ("旧模块隔离", "app/factory.py", "import config\n", "legacy_import"),
        ("core HTTP 框架", "core/types.py", "from aiohttp import web\n", "http_dependency"),
        ("store HTTP 框架", "store/db.py", "import flask\n", "http_dependency"),
        ("未知层", "mystery/service.py", "VALUE = 1\n", "unknown_layer"),
        ("导入未知层", "app/factory.py", "from ccwa.mystery import Service\n", "unknown_dependency"),
        ("包内脚本", "entry.py", "if __name__ == '__main__':\n    print('run')\n", "package_script"),
        ("子进程直接执行包", "app/factory.py", "import subprocess\ndef start():\n    subprocess.run(['python', 'src/ccwa/entry.py'])\n", "package_script"),
        ("动态导入别名", "app/factory.py", "from importlib import import_module as load\ndef f(name):\n    return load(name)\n", "dynamic_import"),
        ("转存动态导入函数", "app/factory.py", "import importlib\nload = importlib.import_module\n", "dynamic_import"),
        ("转存 from 导入函数", "app/factory.py", "from importlib import import_module as load\nother = load\n", "dynamic_import"),
        ("动态执行", "core/types.py", "def f(text):\n    return eval(text)\n", "dynamic_import"),
        ("全局服务容器", "app/factory.py", "SERVICES = {}\n", "global_services"),
        ("全局服务占位", "app/factory.py", "_services: object = None\n", "global_services"),
        ("字符串定位", "query/handler.py", "def f(services):\n    return services['store']\n", "service_locator"),
        ("反射服务", "query/handler.py", "def f(services, key):\n    return getattr(services, key)\n", "service_locator"),
        ("定位器 get", "query/handler.py", "def f(container):\n    return container.get('store')\n", "service_locator"),
        ("全局反射", "query/handler.py", "def f(key):\n    return globals()[key]\n", "service_locator"),
        ("包身份注入", "app/factory.py", "import sys\nsys.modules['src.ccwa'] = object()\n", "package_identity"),
        ("包身份别名注入", "app/factory.py", "from sys import modules\nmodules['src.ccwa'] = object()\n", "package_identity"),
        ("路径插入", "app/factory.py", "import sys\nsys.path.insert(0, 'src')\n", "package_identity"),
        ("顶层读环境", "app/config.py", "from os import getenv as env\nHOME = env('HOME')\n", "import_effect"),
        ("顶层环境下标", "app/config.py", "from os import environ\nHOME = environ['HOME']\n", "import_effect"),
        ("顶层 Path", "app/config.py", "from pathlib import Path\nHOME = Path.home()\n", "import_effect"),
        ("默认参数 IO", "app/config.py", "def f(value=open('data')):\n    return value\n", "import_effect"),
        ("参数注解 IO", "app/config.py", "def f(value: open('data')):\n    return value\n", "import_effect"),
        ("第二版本文件", "app/_version.py", "VERSION = '0.5'\n", "version_source"),
        ("顶层启动", "app/server.py", "build_services(config).start()\n", "import_effect"),
        ("500 行边界允许", "core/types.py", "\n" * 499, None),
        ("文件超限", "core/types.py", "\n" * 501, "file_size"),
    ]
    for name, relative, source, expected in cases:
        errors = check_source("src/ccwa/" + relative, header + source, features, {"config"})
        assert (not errors if expected is None else any(e["code"] == expected for e in errors)), (name, errors)
        print(f"PASS {name}")
    for source, expected in [("VALUE = 1\n", "feature_header"), ("# feature_ids: APP-99\n", "feature_ids"),
                             ('"""# feature_ids: APP-03"""\n', "feature_header"), (header + "def broken(:\n", "syntax")]:
        assert any(e["code"] == expected for e in check_source("src/ccwa/core/x.py", source, features, set()))
    assert any(e["code"] == "import_effect" for e in check_source("src/main.py", header +
               "if __name__ != '__main__':\n    open('data')\n", features, set()))
    with tempfile.TemporaryDirectory(prefix="ccwa-architecture-") as temp:
        root = Path(temp)
        (root / "docs/需求").mkdir(parents=True)
        (root / "docs/需求/功能.md").write_text("## APP-03 运行\n## APP-04 接口\n", encoding="utf-8")
        (root / "src/ccwa").mkdir(parents=True)
        for relative, body in [("src/ccwa/__init__.py", ""), ("src/ccwa/entry.py", "def main():\n    return 0\n"),
                               ("src/main.py", "from ccwa.entry import main\nif __name__ == '__main__':\n    raise SystemExit(main())\n")]:
            (root / relative).write_text(header + body, encoding="utf-8")
        command = [sys.executable, str(Path(__file__).resolve()), "--root", str(root), "--json"]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert result.returncode == 0 and json.loads(result.stdout)["ok"], result
        (root / "src/ccwa/entry.py").write_text(header + "import src.ccwa\n", encoding="utf-8")
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert result.returncode == 1 and not json.loads(result.stdout)["ok"], result
    print(f"架构门禁 self-test：{len(cases) + 7} 项通过（含缺后续层与 CLI 非零阻断）")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    try:
        result = audit(args.root)
    except (OSError, ValueError) as exc:
        print(f"架构检查无法执行：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"架构静态检查：{result['files']} 个新模块，{result['features']} 个合法功能编号")
        for error in result["errors"]:
            print(f"FAIL {error['path']}:{error['line']} [{error['code']}] {error['message']}")
        print("通过；导入无 IO 仍须隔离进程守卫验证" if result["ok"] else f"失败：{len(result['errors'])} 处")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
