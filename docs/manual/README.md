# 旧说明书原料

这里是 0.5.x 之前的产品说明书原料：`data/` 结构化数据、`reading/` 阅读专题、`assets/` 配图。0.5.x 重新定义需求前不动，届时决定去留；新的需求写在 [1-requirements/需求.md](../1-requirements/需求.md)。

本地阅读入口：构建后打开 `../../build/manual/index.html`。页面整合需求、当前功能、使用方法及后续设计；它是生成物，不直接编辑。

我们的文档分工与迭代思路见[三类文档与项目协作](reading/AI_三类文档与项目协作.md)，HTML 顶部提供直达入口。

## 当前研究

- [通信过程分析边界与验证](../2-design/AI_通信过程分析边界与验证.md)：0.5.x 聚焦协议层的分叉方向、协议证据边界与当前实现缺口；包含本地合成实验的限定结论。
- [多 Agent 接入可行性调研](../2-design/AI_多Agent接入可行性调研.md)：选择接线与协议样本时阅读，保留逐客户端的历史静态材料，不代表真实兼容性验收。

这两篇研究正文从本页按 Markdown 阅读，尚未加入独立 HTML 说明书的内嵌参考列表。

Agent 层面的调整与研究统一归独立项目 `ai-harness-observability-260612`，本仓库不维护其研究计划。现有功能和历史材料保留，不代表 0.5.x 继续承担完整 Agent 观测。

## 修改位置

- `data/product-v3.json`：定位、工作流、挂载关系与本版需求修订；编号保持稳定。
- `data/capabilities.json`：原能力库正文；现有/部分状态属于原始基线，不是新一轮验收结果。
- `data/gaps-v3.json`：新增设计；`manual-v3.json`：操作步骤。
- `data/*reading-v3.json`、`principles-v3.json`、`reference-v3.json`：挂入工作流的专题阅读。
- `data/implementation-v3.json`、`tutorial-v3.json` 与 `assets/`：带日期、基线及哈希的实现/截图证据。迁移没有重新验证其中的历史产品能力。
- `reading/`：产品专用读法与术语。开发和使用参考分别从 `../development/`、`../usage/` 的五篇 Markdown 读取；AI_USAGE 继续独立维护。

修改前先登记 issue；已确认的稳定开发规则进入开发约定或 CLAUDE.md，状态和需求决策分别更新对应数据与 issue，不用生成 HTML 替代规则源。

## 构建与验证

仓库根运行 `.venv/Scripts/python.exe tools/build/build_manual.py`。结果在 `build/manual/`：单文件 HTML，以及 Markdown、OPML、JSON 三份导出。

运行 `node tests/manual/verify_manual.cjs` 验证独立 HTML、参考正文、搜索、图片、窄屏和导出。需要 Playwright；可通过当前环境的 NODE_PATH 指向已配置的 Node 模块目录，不在脚本中固定机器路径。验证结果写入 `build/manual-qa/`。

本构建不生成站点。原 V1/V2、废弃开发参考 JSON、历史裁定报告及未消费图片没有迁入。
