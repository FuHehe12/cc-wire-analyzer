# 本地工作约定

软件运行支持 Python 3.10+；本地说明书生成使用 Python 3.12+。安装依赖：`uv sync`；macOS 使用 `uv sync --extra mac`。

- 启动桌面：`uv run python src/desktop.py`。
- 浏览器调试：`uv run python src/app.py`，使用启动日志或数据目录 `port.txt` 的实际端口；模板改后重启服务。
- 测试数据入口：`tests/dev_seed.py`；采集或修改配置的测试先按开发约定双隔离，不能操作真实设置。
- 软件构建入口：`tools/build/build.py`；本地说明书：`uv run python tools/build/build_manual.py`。
- 图标原图：`src/static/icons/app.png`；更换原图后运行 `uv run tools/build/export_icons.py`，统一导出桌面与网页直接使用的图标资源。
- 文档检查：`uv run python tools/checks/doc_audit.py`；具体测试与前端检查见[开发约定的验证章节](docs/development/开发约定.md#八验证改完必须跑什么)。
- 目录检查：`uv run python tools/checks/workspace_audit.py`；检查必需文件、已下线路径、README 链接和发版工作流的边界。

改动前写 issue，读[开发约定](docs/development/开发约定.md)「一、安全不变量（绝不破坏）」和与任务相关的章节。新功能、字段、用法和约束同步到唯一正文；验证记录回填 issue。机械检查不能代替真实界面和语义核对，平台未实测应明确记录。

发版按[开发约定](docs/development/开发约定.md)「发版步骤」一张表走。不改动原始录制，不覆盖其他 agent 的未提交成果。
