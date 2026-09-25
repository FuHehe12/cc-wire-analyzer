# 文档导航

| 任务 | 当前唯一出处 |
|---|---|
| 理解产品、需求与设计 | [product](product/README.md)；当前决定进入 `issues/open/` |
| 改代码时查规则 | [开发约定](development/开发约定.md) |
| 找模块边界与数据流 | [架构总览](development/架构总览.md) |
| agent 操作已安装软件 | [AI_USAGE](usage/AI_USAGE.md) |
| 查接口与字段 | [API契约](usage/API契约.md) |
| 看懂界面与报文 | [界面导览](usage/界面导览.md)、[报文解读](usage/报文解读.md) |
| 给其他 harness 做分析器 | [同类工具构建手册](guides/同类工具构建手册.md) |
| 让开源项目被搜索引擎收录 | [项目曝光与Google搜索收录实战指南](guides/项目曝光与Google搜索收录实战指南.md) |
| 确定 0.5.x 协议层范围与证据边界 | [通信过程分析边界与验证](product/AI_通信过程分析边界与验证.md) |
| 查多客户端接线与协议的历史静态材料 | [多Agent接入可行性调研](product/AI_多Agent接入可行性调研.md) |

Markdown 和产品源文件可编辑；`uv run python tools/build/build_manual.py` 将它们生成一本本地说明书，结果在 `build/manual/index.html`。HTML 是阅读产物，不是另一份可编辑的原始文件。

`AI_USAGE.md` 随软件打包，必须在没有源码仓库时也足以完成操作；必要重复保留。维护规则见[开发约定](development/开发约定.md#十一改动流程issue-先行)「文档维护：一个事实只在一处定义」。

历史依据与验收在 `issues/`。
