# Agent 时序：把几百条请求串起来

> 本文回答：0.5 怎么把一条条请求串成会话、轮、步，配上工具调用和结果，认出子代理，画成时序图，并算出耗时。要做成什么样见台账[Agent 时序](../需求/Agent时序.md)的 SEQ 各条和[整体要求](../需求/整体要求.md) NFR-09、NFR-10；分层和全局规矩见[架构总览](架构总览.md)；Claude Code 自己在请求里给了哪些信息见参考里的 [Claude Code 的请求种类](../参考/Claude_Code的请求种类.md)。
>
> 读者：维护者和开发 AI。0.5 程序已按本文实现；实现和本文有出入时，以功能台账写的现状为准，并回来改本文。代码里用到的字段名放在代码格式里，第一次出现时附一句解释。

![会话、轮、步、子代理的关系](../assets/会话轮步.svg)

## 一、几个概念

| 概念 | 意思 |
|---|---|
| 步 | 一次请求加它的响应，时序图上的一个点 |
| 轮 | 一条用户输入到 Agent 停下来等下一条输入。报文里一般没有明确的边界，大多是推断的 |
| 会话 | 客户端里的一次对话。有客户端报的会话号就用它；没有就只给出「可能是同一个会话」的候选分组 |
| 执行者 | 一个会话里可能有主线和几个子代理在同时干活，每个是一个执行者。只在客户端明确报了的时候才认 |
| 工具调用 | 某次响应里具体的一处调用 |
| 工具结果 | 客户端后面发回来的结果，可能重复发、可能没有、可能对不上 |
| 子代理 | 派生出来的执行者，和主线可能共用一个会话号，也可能有自己的 |
| 辅助请求 | 不属于主对话的请求，比如生成标题、安全审查、算 token |

## 二、身份和关系分开存

会话、执行者、上下文承接、父子派生、工具触发，这几样分开记。每条关系记：是什么关系、从哪到哪、有多确定、依据是什么、用的哪个版本的规则。确定程度只有三档：客户端明确报告、推断、未确定。不给推断编一个百分比；判不出唯一答案就保留候选。

| 关系 | 靠什么建立 | 推不出什么 |
|---|---|---|
| 属于哪个会话 | 客户端在它自己的范围里报的会话号（opencode、dsh 默认路线会报）；没有就只建候选分组 | 同一个会话号不代表同一个进程、同一轮或同一个模型 |
| 属于哪个执行者 | 客户端明确报的执行者或实例编号；opencode 的子会话可以当成一个执行者 | 一个会话里可以有好几个执行者；没有信号时不能拿会话号或启动编号冒充执行者 |
| 上下文承接 | 上游响应的引用，或者消息、条目一条条精确对得上 | 复制、重放、分叉都会共享历史，不能据此证明是同一个会话 |
| 父子派生 | 明确的父会话或父执行者信号，并记下父的是哪一种 | 不知道是哪一次工具调用派生的 |
| 工具触发 | 明确的「这个调用编号对应那个子会话」的信号 | 不证明子任务最后做对了 |

**会话归属**：客户端报了会话号就用。没报的，用「这次请求的历史是不是接着上次的」来建立上下文关系和候选分组；但复制、分叉、重试也会共享历史，所以这只能算候选。依据不够就不硬归，这条请求单独显示。缓存键（`prompt_cache_key`）和一键启动的编号都永远不当会话号用。写入时去重用到的「两块内容很像」和这里的「上下文是接着的」是两回事，不能拿去重的参照关系来判断会话或父子。

「范围」包括：这批数据是哪台机器录的、哪家客户端、能确认的身份范围；一键启动和上游地址留作证据。从别的机器导入的数据，不因为会话号字符串一样就自动合并；换了厂商，也不能把客户端明确说是同一个的会话拆开。

## 三、子代理：各家客户端的信号

子代理的通用定义是「派生出来的执行者」，它的会话号可能和父级相同，也可能不同；opencode 的子会话只是其中一种情况。各家客户端的信号不同，每家写一个小插件补充；缺了插件照样能划分，只是更多标成未确定。实验时客户端写在本机的日志可以用来核对答案，但产品不会去读这些日志（NFR-09）。

**opencode（v2.0.15 实测）**：子代理的请求头里有父会话号，能确认父会话；父级下一次请求里，子代理工具的结果写着子会话号和「已完成」，再结合协议层统一出来的调用编号（三种协议里分别叫 `tool_call_id`、`call_id`、`tool_use_id`），才能确定是哪一次工具调用派生的。插件只在认得的版本、认得的工具名和结果位置上识别这种写法，并保留原文依据；正文里随便出现同样的标签不算。版本不认识就降成「未确定」，不去搜相似的任务描述来补连线。

**Claude Code（2.1.280 实测）**：主线和子代理共用一个会话号；两个并行的子代理甚至可能用同一个工具调用编号，所以「会话号加调用编号」也配不准。只有线上真的带了独立的执行者编号时，才能据此区分。

**dsh（0.1.5-rc.1 实测）**：默认路线下，子代理不管是新开还是分叉出来的，都有自己的会话号，但请求里没有父会话号，不能猜父子关系；另一条路线这一轮连会话号都没看到。

## 四、轮和执行者

业务上的一轮是「一次用户输入到 Agent 停下来等下一次输入」。但模型报文里一般没有「人刚按了发送」和「现在在等」这样的事件：user 角色也可能是工具结果、附件、系统注入、压缩后的摘要；重试会把同一句话再发一遍。不能见到 user 就当是人按了发送。

所以分两种：客户端报了输入编号或轮编号就用；没报就给出**推断的轮**，记下依据（出现了一条新的、不是工具结果的输入，以及上下文的变化），结束的边界不标成已确认。上下文接不上的时候不做轮统计，就停留在一步一步的列表。执行者只在客户端明确报了的时候才建立；不能根据时间空档或者子进程号凭空造出一个执行者。

比较两段历史是不是一样：先用长度和校验值快速筛，再逐条核对；校验值只用来少读数据，不能当作「相同」的证明。压缩上下文、换模型、换协议让历史变了样时，在图上留一个断点；不为了图好看硬接上。

## 五、工具调用和工具结果

一次新的工具调用，由「第几步、第几个候选、第几个条目」确定它在本地的身份；协议里的调用编号只用来配对。后面请求的历史里再出现同一个调用，是它的又一次出现，不再算一次新调用。

配对要同时满足：来源一致，在同一个执行者或同一条上下文支路上（不知道执行者时，只在没有歧义的会话范围里），调用编号对得上，先后顺序成立，候选只有一个。结果可能隔几步才出现；编号冲突、有好几条分支、或者只在导入的历史里见过，就标「有歧义」或「只在历史里见过」。每次结果发回来都留一条记录，显示时可以合并，但内容不同的不能互相覆盖。跨协议改写过编号的，只保存能证明的对应关系，不靠名字相似硬接。

- **客户端执行的工具**：响应里的调用，对应后面某次请求里的结果。还没看到结果时状态是「尚未看到结果」，不是失败。
- **服务端执行的工具**（如联网搜索）：调用、结果、进度都在同一个响应里，单独关联，不要求下一次请求补结果。
- **结果的状态**只有三种：报了错、没有错误标记、未知。只有明确的错误字段或能核对的客户端结构才算「报了错」。没有错误标记不证明成功。
- dsh 用的模型代码在改写历史时，会给缺结果的工具调用补一条错误消息。这说明「报文里有工具结果」也不等于工具真的跑过。本工具展示客户端提交了什么，不要求接入客户端内部，也不把报文里的事实说成执行事实。

## 六、时序图

时序图的基本节点是一步，工具和输出条目按需展开。有执行者信息时每个执行者一条泳道，外面按会话分组；只有会话号时一个会话一条泳道并标「执行者未知」；都没有就单独显示。

时间先后、上下文承接、父子派生、工具触发四种连线分别命名、分开画，只有工具触发有明确依据时才连到具体的调用上。并发的请求在时间上可以重叠，时间先后不代表因果。只是候选的关系默认不画进确定的图里；关系出现冲突或者绕成圈，就显示「关系错误」，不改时间来掩盖。重试分组、按轮折叠只是为了好看，原始的每一步始终都能点开。

## 七、耗时怎么算

能观察到的是通信花了多久、工具结果隔了多久发回来；模型内部思考了多久、工具真正执行了多久、任务有没有完成，都推不出来。每个数都带着「按什么算的」和「数据够不够」，数据不够就返回空。下面都是代理这里观察到的时间，不等于客户端屏幕上显示的时间。

| 显示的项目 | 怎么算 |
|---|---|
| 请求上传用时 | 请求体收完的时刻 − 第一次收到请求的时刻 |
| 等第一个字节 | 响应正文第一块到达 − 发给上游完成；响应头到达另外列 |
| 等第一段正文 / 思考 / 工具调用 | 对应种类第一段非空内容能完整解码的时刻 − 发给上游完成 |
| 正文 / 思考陆续到达用时 | 这一类最后一段非空内容 − 第一段；只有一段就是 0，表示只看到一个时刻 |
| 总通信时间 | 这一步结束 − 第一次收到请求 |
| 工具结果隔了多久发回来 | 带着结果的那次请求被代理看到的时刻 − 调用参数完整到手的时刻 |

几段「陆续到达用时」可能重叠，不能相加说成模型总用时；等第一段思考的时间、思考 token 数，也不能倒推出模型内部想了多久。工具结果隔的时间里包括排队、等你确认、并发的其他工具、打包和网络，不能分摊给并发的几个工具说成各自的执行时间。时间先后不清楚，或者两个代理进程的时钟没法比，这项就不给。

压缩过的流式响应要逐块重放，一个事件的时间取「让它能完整解码的最后一个原始块的到达时间」。所以必须保留每一块的位置、长度和顺序（见[录制与存储](录制与存储.md)「一步里记什么」）；只存最终文本再配一串时间，是还原不出这个的。墙上时间只用来显示，要跨进程统计关键路径，先处理时钟不可比和数据缺口。

## 八、模块和内部接口

全局身份和查询快照见[公共接口](公共接口.md)，解析条目和来源定位见[协议解析](协议解析.md)。时序层接收 `NormalizedExchange` 的只读投影，不重解析 JSON，也不以去重块作为关系依据。

规则表在导入时只定义纯数据；索引、事实读取器、时钟、客户端信号适配器和调度器由 build_services 注入。模块不在导入时读配置/环境、扫描录制、建线程或连接数据库；跨日计算仅在显式查询或重建调度后进行。

| 模块 | 主要接口 | 责任 |
|---|---|---|
| `timeline/signals/{claude,opencode,dsh}.py` | `extract(parsed) -> list[IdentitySignal]` | 有版本的客户端信号提取；所有规则附来源位置 |
| `timeline/kinds.py` | `classify(parsed, signals, context) -> RequestClassification` | 请求种类和辅助标记的唯一入口；规则按客户端版本登记 |
| `timeline/context.py` | `find_predecessors(step, index, budget) -> ContextCandidates` | 服务端 response 引用、精确历史承接、分叉和歧义 |
| `timeline/identity.py` | `assign(step, signals) -> Membership` | 会话和执行者分别确定，来源隔离 |
| `timeline/turns.py` | `build_turns(branch, signals) -> list[Turn]` | 新输入、重试、机器输入的轮划分 |
| `timeline/tools.py` | `pair(calls, results, relations) -> PairingResult` | 调用与每次结果出现的配对 |
| `timeline/timing.py` | `measure(step, arrivals, parsed) -> Timing` | 单调时间、内容就绪和缺数据原因 |
| `timeline/graph.py` | `project(ctx, scope) -> TimelineGraph` | 泳道、点、边、折叠分组；数据与像素布局分开 |
| `timeline/service.py` | `rebuild(scope, ctx, job)`、`apply_commits(events)` | 受影响范围重算并发布缓存，更新会话目录 |

`IdentitySignal = {type,value,namespace?,source_ref,client,client_version?,detector_version,confidence}`；`confidence=reported|inferred|unresolved` 对应本篇第二节三档，不使用模型概率。命名空间由源身份与明确的客户端安装/账户范围共同确定；没有足够身份范围时标 `namespace_incomplete`，不拿不同来源的同字符串合并。`Membership = {session_id?,client_session_id?,actor_id?,confidence,evidence[],candidate_group_id?}`；`client_session_id` 保留客户端原文，Q-17 精确查这个字段。

`membership` 调度标志由查询层展示为 `not_computed|computed`；只有 computed 才附本节 Membership 及其 confidence。阶段 B 尚未启用 timeline，步骤的派生 session_id/turn_id/actor_id 都为空，membership=not_computed，不能把未运行算法显示成 unresolved，也不能由 client_session_id 直接造本机会话。阶段 C 启用 timeline 后，从事实和协议结果重建新能力代际，跨日目录只有完整发布后才提供会话查询。

`Session = {session_id,source_id,client,client_session_id?,namespace,first_seen_at,last_seen_at,step_count,turn_count?,actors[],membership_state,coverage}`。本机会话编号由身份范围、客户端编号和划分版本确定性生成，和日期无关；同版本重建稳定，换划分版本按公共接口以快照解析旧 ID。无明确编号的候选分组单独给 `candidate_group_id`，不冒充已确认会话。`Actor = {actor_id,reported_actor_id,identity_scope,evidence[]}`。执行者身份只能从明确报告中生成，不能拿 `launch_id` 或会话编号顶替。

`Relation = {relation_id, type, from_ref, to_ref, confidence, evidence[], rule_version, state, alternatives[]}`。`type` 为 `context`、`parent_session`、`parent_executor`、`trigger`、`chronological`；`state` 为 `accepted`、`candidate`、`conflict`、`source_missing`。`from_ref/to_ref` 是带类型的 `step/session/executor/call` 引用。`Evidence = {rule_id, source_refs[], compared_refs[], explanation_key}`；解释只说明用到的信号，不写模型猜测。

`Turn = {turn_id, branch_id, input_refs[], origin:human|machine, origin_basis, boundary:reported|inferred, step_ids[], end_state, coverage}`。发起者没有机器证据时仍按人发起显示，`origin_basis=default_human` 明说依据；不能把默认显示当成客户端已经确认了真人输入。边界不完整时 `end_state=unknown`，不会因某一步协议完成就推断 Agent 任务完成。

`TurnOutline={turn_id,session_id,branch_id,origin,origin_basis,boundary,input_parts[],steps[],tools[],end_state,coverage}` 是 Turn 的有界查询投影。input_parts 为 `part_id,step_id,preview,unicode_chars,read_link`；steps 为按本篇顺序排列的 `step_id,kind,status,capture_state,parse_state`；tools 为 `tool_call_id,name,state,result_occurrence_count`。预览最多 160 个字符，数组仍受公共预算和续页机制约束，完整内容按引用读取；不把最后一条协议结束原因当成整轮行为完成。`TimelinePage` 是本篇 TimelineGraph 经公共分页规则裁分后的投影，字段名不另起一套。

### 请求种类与辅助请求

`RequestClassification={kind:RequestKind,auxiliary:bool|null,rule_id,rule_version,confidence:reported|inferred|unresolved,evidence[],candidates[],reason?}`。公开 kind 由 `timeline/kinds.py` 一处产生，协议层只提供结构和来源，UI/统计不再分类。下表是首版 RequestKind 与必须满足的判据；实现后枚举、规则优先级和词表由该模块常量生成，具体客户端措辞放有测试样本和版本范围的规则表，不复制到其他模块。

| kind | 判据与优先级 | auxiliary |
|---|---|---|
| count_tokens | 1：已识别协议的精确 token-count 端点和对应请求结构；不能仅在任意 URL 文本中找子串 | true |
| security | 2：已核验客户端版本的安全审查 system 位置、结构和模板联合匹配；普通用户/工具正文中的标签不算 | true |
| title | 3：该客户端命名请求的结构化格式且无工具；4：已核验 system 标题模板兜底；不能把任意客户端 json_schema 都叫标题 | true |
| compact | 5：已核验 system/新增输入的压缩模板或明确压缩用途声明；普通摘要内容不算 | true |
| subagent | 6：在约定的客户端头/计费结构中明确报告子代理身份；工具名或短 prompt 不能替代 | false |
| self_prompt | 7：已确定的轮首新增输入精确匹配客户端注入模板，附来源和边界依据；只在历史里见过同句不算 | true |
| hook_eval | 8：已核验 system 的停止条件判断模板与相应请求结构 | true |
| notify_eval | 9：无工具且命中已核验 system 的通知判断模板和输入结构 | true |
| main | 11：已核验主对话声明；12：仅在有证据支持此规则的客户端版本，完整工具请求可作主线兜底 | false |
| quota_probe | 13：已核验客户端的精确 quota 输入、token 上限、无 system/工具的联合形状 | true |
| other | 10：已核验 Claude Code 对话形状却无工具且未匹配辅助规则；14：其余未能确定或互相矛盾的情况 | null |

优先级按数字从小到大，门 10 在主线之前；具体 Claude Code 事实与样本基线见[Claude Code 的请求种类](../参考/Claude_Code的请求种类.md)。带客户端版本范围的结构规则在未经核验的版本不强套，改为 other 并附候选与原因；opencode/dsh 只有同等证据的规则才启用，不继承 Claude Code 的措辞兜底。互相矛盾的明确身份信号返回 other、confidence=unresolved 并列候选。不能根据流式/非流式、输出长度、模型便宜程度或时间相近判断种类。

辅助是对本条请求用途的分类，不是父子关系，也不证明其执行成功；辅助请求仍保留录制、会话成员与错误。原文出现明确会话号才挂入该会话，未知执行者不拿最近的主请求替代。kind=other 表示已经判过仍无法归类；timeline 未启用或尚未算到时查询 kind=null 并保留 not_computed/pending，不伪装成 other。安全审查的结构化正文由协议 SpecialRequest 提供，本层不再解析一次；self_prompt 的判定与轮发起者 origin 分开保存，普通机器通知不能一律变辅助。

## 九、确定性的判定顺序

1. 先按源身份读取全部相关日期的解析投影，提取明确会话/执行者/父级/输入信号；客户端插件只增补信号，不覆盖协议条目。
2. 对服务端 response 引用精确匹配同一源、同一上游身份空间内已经录到的响应 ID。只有一个目标才建 `context`；重复 ID 保留候选，没录到则 `source_missing`。
3. 对无显式引用的请求，将角色、容器顺序、item 类型和可确认内容构成上下文序列。长度与 SHA-256 筛选后，逐项读取正文或参数核对；成功解析的工具参数采用排序键的规范 JSON，忽略无意义的空白和键顺序，原始流仍逐字保留。匹配完整前驱历史与响应后只建立 `inferred` 的上下文承接；相同前缀不证明同会话。
4. 有明确会话号则在身份范围内归会话；没有则只把可连的上下文分成候选分组。存在多个同样匹配的前驱时保留多候选，并行分支不任取最近一条。
5. 辅助请求保留在会话中，但不加入主对话轮。建轮时先使用明确输入/轮号；没有时，在唯一上下文支路中识别新增、非工具结果的输入。重发同一个未完成请求是重试候选，即使未报会话号也按来源、客户端和上游范围核对，不新开真人轮。用户重复发同一句但历史不同，仍可形成新轮。机器轮必须有已核验的机器注入结构或明确子代理身份；多个文本块混有人类输入时不能只因首块是通知就降级整轮。完整提醒旁注不单独开轮，也不改写原始文本。

前驱不确定且最后一个 user 容器有非工具输入时，保留独立轮并标记 `predecessor_unresolved`；不选择任一候选前驱。没有新增输入的孤立步骤、辅助步骤仍在会话的「辅助请求与未归轮报文」中逐条可打开。工具结果先按唯一上下文支路配对，共享会话号不覆盖这项更具体的证据。

Chat 协议的 content、reasoning_content、tool_calls 是独立对象字段，流式到达顺序不表示对象字段顺序；比较时按字段归组、工具数组编号排序，content 数组内部顺序仍保持。客户端省略的空标量文本和空标量思考不构成上下文断裂；非空思考被省略仍不能当作相同。260928 真实录制核对了 OpenCode `opencode/latest/2.0.15/cli` 与 DSH `deepseek-harness/0.1.5-rc.2` 的报文头；后者是适配包版本，与启动器 0.1.5-rc.1 分开。两者已核验版本的明确系统标题声明登记为辅助 title，未知版本仍保留 other，不把这些模板套给其他客户端。
6. 工具配对、父子和触发各算各的。最后检查层次冲突和图环，冲突返回数据而不是“修正”时间或删点。

精确上下文采用带类型的序列，不把多个文本用无分隔字符串拼接；工具 ID 改写、思考省略、上下文压缩、协议转换会造成不可比，返回 `context_break`。允许客户端明确的压缩信号说明断点原因，不能用编辑距离阈值自动接回。图上的“重试”是 `RetryGroup = {step_ids, confidence, reason, evidence}`：同线路/分支、请求规范内容相同、前一步失败或未结束才列候选；HTTP 请求仍逐条保留。

上下文断开且没有新的真人输入时，工具证据可以让步骤回到原轮：请求尾部只含工具结果容器（允许完整的已核验提醒旁注），每个结果都唯一配对本会话已录的客户端工具调用，调用的规范化内容与原调用逐字一致，且全部落在同一轮，则该步继承那一轮，coverage 增加 `tool_result_continuation`。这一续接不修复上下文历史边（`context_break` 保留），也不证明执行；配对依据保留来源引用。共享会话号且无执行者身份、新的真人输入、媒体内容、跨轮的多个调用、参数变化或任何一处歧义都会停止续接，按未归轮处理。

上下文候选索引以源、明确身份范围、序列长度和末端条目哈希查找。每步最多核对 64 个候选、64MiB 文本、100ms 一个时间片；超预算返回 `candidate_budget_exceeded` 和剩余数，交后台作业继续，不能从已扫描候选中挑一个当唯一答案。处理的日期和实际扫描范围写进 coverage，跨日关系不用“每天重置”的捷径。

### 工具配对的判定表

`ToolCall = {tool_call_id, step_id, part_id, candidate_index, ordinal, call_id?, name?, execution, input_ref, parameters_ready_at?, state, result_occurrences[], pairing_evidence[]}`；`tool_call_id` 由原始响应发生位置生成，与协议调用 ID 无关。`ResultOccurrence = {occurrence_id, step_id, part_id, call_id?, content_ref, content_hash, error_marker, first_seen, paired_tool_call_ids[], pairing_state}`。同一结果在十次历史里回传，保存十次出现，但工具调用次数只算一处实际响应调用；历史里只有调用、没录到原响应时单列 `history_only`。

| 条件 | 配对结果 |
|---|---|
| 同一源、同一明确执行者或唯一上下文支路、调用 ID 相同、顺序可成立、只有一个候选 | `paired`，列依据和所有结果出现 |
| 多个执行者用了同一个调用 ID，结果执行者未知 | `ambiguous`，完整列候选，结果不分摊给每个调用 |
| 结果先出现，调用只在请求历史里出现 | `history_only`，展示历史证据，不新增实测调用次数 |
| 响应调用存在，后续请求尚未出现结果 | `pending`，显示“尚未看到结果” |
| 同一响应里有服务端调用和结果 | 在该响应输出条目内按服务端协议 ID 配对，`execution=server` |
| 调用 ID 缺失或存在无法核验的改写 | `unmatched`，不靠工具名、参数文本或时间距离硬配 |

同一调用收到内容不同的多份结果时全部保留并标 `multiple_distinct_results`。结果重复与否按类型、长度、哈希初筛，再核对全文；错误状态只取明确字段。Claude Code 的任务描述子串匹配仅可产生候选说明，不沿用旧版 `build_dag()` 中的匹配即确定触发边；这就是旧代码需改造的实质。

## 十、缓存、增量和图数据

下表定义时序域的表；代际和有效缓存修订区间由[录制与存储](录制与存储.md)统一管理，表主键均加 `generation_id,valid_from_revision`。跨日引用使用公共身份，不对其他日库建立 SQL 外键。

| 表 | 域主键 | 关键字段与索引 |
|---|---|---|
| `memberships` | `exchange_id` | session/executor/candidate_group、依据、规则版本；索引 session 和 executor |
| `request_classifications` | `exchange_id` | kind、auxiliary、rule/version、confidence、evidence/candidates；索引 kind；与归属修订同批发布 |
| `relations` | `relation_id` | 类型、两端全局引用、状态、证据；索引 from/to/type |
| `turns` | `turn_id` | branch、input refs、origin、boundary、end_state |
| `turn_steps` | `(turn_id,exchange_id)` | 步在轮内的稳定序号，属于关系的依据 |
| `tool_calls` | `tool_call_id` | item、call_id、name、execution、状态；索引 `(call_id,name)` |
| `result_occurrences` | `occurrence_id` | item、内容引用、配对状态、明确错误标记 |
| `tool_pairs` | `(tool_call_id,occurrence_id)` | 证据与配对级别；同库对 call/result 建外键 |
| `timings` | `exchange_id` | 各指标值、basis、quality、missing_reason |

增量提交可能影响本步、明确上下文后继、同调用 ID 的待配对结果和同会话轮统计。索引记录反向依赖；重算受影响集合，不能只重算新来的这一步。影响集合超 1,000 步或碰到规则版本变化时，提交该会话的后台重建作业，旧代际继续提供查询并标计算水位。跨日发布使用[录制与存储](录制与存储.md)「跨日会话目录的发布与查询冻结」定义的 GenerationRef 向量与 catalog 原子切换；同一 generation 的每次归属纠正也分配 cache_revision，并版本化会话成员行。查询只根据冻结的 membership_catalog_revision 和 resolved_days 读取历史成员，不能翻页时再查当前会话目录。

`TimelineGraph = {lanes[], nodes[], edges[], groups[], external_refs[], coverage}`。`Lane={lane_id,session_id?,actor_id?,label_ref,identity_state}`；`Node={step_id,lane_id?,turn_id?,started_at,ended_at?,kind,status,timing_ref}`；`Edge` 就是 `Relation` 的显示投影；`Group={group_id,type:turn|retry|tool_cycle,step_ids[],summary}`。后端不输出像素坐标；前端按[界面规格](界面规格.md)布局。分页边两端未在本页时，返回 `external_refs` 和直接定位链接，不能把边静默丢掉。折叠节点附被折叠步数、错误数和不确定数。

`sessions.timeline` 可同时传 `snapshot_id` 与非空 `turn_id`，仅选择冻结会话范围内属于该轮的步，再计数与分页。`data.coverage.total_steps` 是所选轮的总步数；省略 `turn_id` 时是整个会话范围的总步数。游标冻结轮号，续页若另传不同轮号报 `cursor_mismatch`。指向另一轮或本轮页外节点的已记录关系仍返回 `external_refs`，不会因为选轮或分页而删掉。

运行时重建使用 `store/timeline_spool.py` 的私有 SQLite 工作索引；`timeline/indexed*.py` 逐步完成身份、上下文候选、图环检查、轮、工具配对和关系投影。步骤、候选索引、DFS 栈、关系、轮成员和最终成员清单均落到工作库，Python 不持有整来源的步骤或关系集合。SQLite 页缓存为 2MiB、临时排序使用文件；协议输入和派生输出按 32 步分批，当前正文比较继续遵守候选/字节预算。工作库按冻结根向量与规则版本标识，每个完成阶段提交检查点；取消、崩溃或重启后跳过已完成阶段，未提交阶段重算。事实变化使用另一组工作索引，不混用旧输入。中间输出代际始终私有，最后由一个 catalog 事务流式核对并发布全部成员和各日根；失败保留旧根。合成固定大小步骤的内存增长、跨批关系、取消后恢复单列测试，实际历史耗时和整个进程的峰值仍按对应数据规模实测。

请求列表按入库顺序倒排，排序的完整定义在[公共接口](公共接口.md)。会话内按 `(order_utc_us,run_id,started_mono_ns,step_id)` 展示：`order_utc_us` 使用 run 的初始墙钟加单调增量折算，只用于排列，原始墙钟仍显示。旧迁移记录缺单调时间时退到原始墙钟，再用稳定 step_id 决胜；墙钟跳变的区段附 `clock_discontinuity`。跨 run 的折算时间仅提供可重复显示，不能证明因果或用于精确耗时；并发和不可比仍保留。

## 十一、时间指标的类型与聚合

`TimingValue = {value_ms:float|null, basis, quality:exact|partial|unavailable, missing_reason?, source_refs[]}`；`Timing` 字段为 `upload`、`response_headers`、`first_byte`、`first_text`、`first_reasoning`、`first_tool_call`、`text_span`、`reasoning_span`、`communication_total`。计算公式只在本篇「耗时怎么算」定义，接口和 UI 不重新算。缺必要时间、跨 run 单调时钟不可比、数值为负、原文缺口导致就绪时刻不明都返回空并给原因。

工具的 `result_return_gap` 取完整调用参数就绪与结果请求首字节的同 run 单调时间差；若只在不同进程记录两端，仍可显示两端墙钟，差值为空。并行工具均有自己的观察间隔，不能拿这一段时间平均分配。轮同时给 `observed_span`（最早开始到最晚结束）与 `communication_sum`（各步通信时间之和），字段和标签都分开；前者缺边界时标 partial，后者不能叫“轮实际执行用时”。跨会话汇总附参与和跳过数，空值不当零纳入平均。

## 十二、实现验收与现存证据边界

| 样本 | 验收结果 |
|---|---|
| 三客户端、三协议、跨午夜的明确会话号 | 会话身份不随日期/模型/协议变化；请求列表入库顺序独立 |
| 去掉全部客户端私有头 | 协议解析正常、候选上下文可建立、会话和执行者明确未确定 |
| 复制历史、双分支、两个执行者同 call_id | 不产生唯一假父级/工具配对；备选证据可查看 |
| 真人人工重发同句、机器注入、失败后重试 | 真人轮不降级；重试保留独立步；机器轮不隐藏 |
| 工具重复回传、迟到、不同内容、无结果 | 次数按响应调用计，结果出现逐次保留，pending 不算失败 |
| 未知版本子代理格式、安全审查正文伪装 | 插件降级为候选或未知，不能凭相似文本造确定边 |
| 请求种类与辅助标记 | 首版每个 kind 一正例/一近似反例；结构化普通请求、历史模板、无工具、冲突身份、未知版本均不误入主线/辅助；过滤/统计/三语词表与同一枚举一致 |
| 时钟回退、不同 run、流式压缩 | 不出负用时；跨进程不报假精确值；就绪时间与块手算一致 |
| 清缓存/换规则/读第二页时新增结果 | 同版本重建一致，旧快照不变，新查询读到新关系 |
| 同代际跨日归属纠正 | 会话 A 原来跨两日，后验关系把第二日某步归 B；旧快照后页及重复读取仍保留 A 原成员，新快照看到 B，旧日期集合不扩大不缩小 |

准确率验收的标准答案来自隔离客户端本地记录，报告须列明全部请求数、明确身份可核对数、未确定数、错误数及人工抽查范围。运行程序只使用录制证据；开发核对工具不打包。真实方言和 macOS 样本未跑过时在测试记录写缺口，不把规格完成登记为 SEQ 功能验收完成。
