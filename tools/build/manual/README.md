# 本地说明书生成器

这套 V3 生成器对应历史产品材料，当前仓库没有它所需的 docs/manual 数据；现行阅读站使用 `python tools/build/build_docs.py`。下文仅说明历史工具的输入。

历史运行方式：从仓库根运行 `python tools/build/build_manual.py`（Python 3.12）。入口调用 V3 生成器，结果在 `build/manual/`。

`layout.py` 集中定义仓库、产品数据、模板和构建路径；`build_product.py` 组装稳定节点与导出；`book_bundle.py` 内嵌图片、脚本及 Markdown 正文。模板和第三方离线渲染资源分别在 `templates/`、`vendor/`，许可见 `vendor/NOTICE.txt`。

构建只消费本仓库 历史 `docs/manual/` 数据和当前 `docs/操作/`、`docs/使用/`；不消费 public 冻结副本或历史归档。历史证据标注保留，不随构建改成当前验收。
