# 本地工作约定

当前分支按 `.python-version` 固定解释器，运行与打包门槛由 `runtime_audit.py` 核验，技术选择的说明在工程方案《工程与实施》。安装依赖：`uv sync --locked --managed-python`；macOS 加 `--extra mac`。验证和打包均先跑 `uv run python tools/checks/runtime_audit.py`，不满足 SQLite 门槛就失败；旧产品入口保持到 D3。

- 启动桌面：`uv run python src/main.py`；只启动后台服务：`uv run python src/main.py serve`，浏览器打开服务地址下的 `/v05/`，端口看启动输出；模板改后重启服务。0.4 的 `src/desktop.py`、`src/app.py` 保留到旧入口下线，只用于对照旧版。
- 隔离试用：启动前把 `CCWA_V05_HOME` 和 `CCWA_V05_DISCOVERY_HOME` 设成两个不同的绝对路径；采集或修改配置的测试先按开发约定双隔离，不能操作真实设置。0.5 的合成样本在 `tests/v05/support/`，`tests/dev_seed.py` 只给 0.4 用。
- 软件构建入口：`tools/build/build.py`；本地文档：`uv run python tools/build/build_docs.py`，产物位于 `build/docs/`。
- 图标：设计源是 `tools/build/app_icon.html`（Canvas 代码绘制，浏览器打开即可预览）；改完运行 `uv run tools/build/render_icon.py` 生成原图 `src/static/icons/app.png`，再运行 `uv run tools/build/export_icons.py` 统一导出桌面与网页直接使用的图标资源。
- 改完代码跑全部检查：`uv run python tools/checks/verify_all.py`（语法、程序说明构建、程序文档与目录检查、自动测试；CI 跑同一个脚本，规划正文需另外显式提供）。需要浏览器的手动检查见[开发约定](docs/开发/界面.md)「改完界面跑两个手动探针」。改了哪些文件该守哪些规矩：`uv run python tools/checks/rules_for.py`。

改动前写 issue，读[开发约定](docs/开发/开发约定.md)开头的录制与转发安全原则和与任务相关的那几篇。新功能、字段、用法和约束同步到唯一正文；验证记录回填 issue。机械检查不能代替真实界面和语义核对，平台未实测应明确记录。

发版按[开发约定](docs/开发/发版.md)「发版步骤」一张表走。不改动原始录制，不覆盖其他 agent 的未提交成果。

完整工作区：使用 `uv run python tools/build/build_docs.py --planning-root ../planning` 生成 `build/workspace-docs/`，保留统一阅读体验。规划材料按自己的历史方式维护；功能编号与源码路径索引只用于程序核对，不能替代阅读对应需求正文。
