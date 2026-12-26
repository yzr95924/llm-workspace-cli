# 查询流程

综合 wiki 内容页与 `discussions/` 草稿回答问题；用户要求归档时再把结论写回 wiki。

## 流程

1. 读 wiki 根 `AGENTS.md` 与 `wiki/index.md`；用问题关键词检索 `discussions/` 的文件名
   与正文，只读直接相关草稿（跳过已标转正 / 废弃的草稿）；候选页不足或证据不够时对
   `wiki/` 做全域关键词搜索
2. 按 index、页面标题、`tags` 和入链定位候选页；只读直接相关页面（3-10 页
   为常见范围，候选不足时不硬凑、候选过多时分批读）。raw 默认不读，仅以下情况读 raw：
   source 摘要与 raw 疑似矛盾，或用户明确要求围绕指定 `raw/` 原文精读核对；log 只帮判断近期动作，不当证据
3. 作答时综合内容，不拼接页面原文：
   - 正文默认不挂来源路径或 URL，文末也不附参考文献 / 参考链接清单；仅以下情况
     点名来源并给具体路径或链接：引用 discussions 草稿（标 `（讨论稿，未整理）`）、
     证据冲突或 `contested` 页（两说并列）、维护提醒、用户追问出处
   - 混入 wiki 外网络信息或常识时一句交代边界，默认只提来源名；用户要链接时再附
     1-2 个最终采用的 URL
   - 本轮已读页面里发现明显维护隐患时，在答案外附 1-3 行提醒且不代改：如冲突双方
     未标 `contested`（提醒补标注，处理见[章节](page-templates.md#矛盾处理)）、
     近义重叠页、已有 comparison / synthesis 漏掉同主题新 source、`wiki/index.md`
     摘要与正文脱节
   - 上述提醒只基于本轮已读页面，不额外全仓扫描；没发现不提
   - discussions 与 wiki 冲突不按草稿新旧覆盖，交用户裁定；raw 与 wiki 摘要矛盾时
     以 raw 为准并在交付说明提醒用户修正摘要
4. 普通查询默认只回答，不主动提议归档；仅当用户明确要求归档或沉淀时，再给出页面类型
   （comparison 或 synthesis）、标题与目标路径，经用户确认后再执行；未确认前不建页、不改 index、不记 log
5. 结论依赖本轮网页调研且用户要求归档时，只导入最终采用的关键网页：先在当前
   OpenCode session 用 WebFetch 取得内容，再按 ingest 流程的
   [章节](ingest-workflow.md#网页参考快照导入)写入 `raw/web/` 并建
   source 页；搜索摘要、排除项和重复转载不导入。普通问答不写 raw
6. 用户确认归档后先读 `wiki/log.md` 最近约 30 行与 `wiki/tags.md`，再建页。
   命令模板（synthesis 同理）：

   ```bash
   llmw wiki write new --type=comparison --slug=<slug> --title=<t> --description=<d> --tags=<tag>
   ```

   类型字段、正文规格与写作规则见[章节](page-templates.md#页面规格)与[章节](page-templates.md#写作规则)。
   comparison 手动补 `compared:`；synthesis 手动补 `threads:`，`sources:` 用
   `llmw wiki write new --sources=<path>` 传入（按 wiki/ 内容根相对路径）。
   依赖 discussions、新 raw 或外部仓新事实的结论先转正式 source 页再归档；
   归档页只引用 wiki 内页

## 交互补充与修订

- 尚无定论的讨论留在 `discussions/`，不写入 `wiki/`
- 草稿结论已正式进入 `wiki/` 或已废弃时，交用户决定删除、移入 `raw/articles/` 转正，
  或在草稿顶部标注“已转正至 `<page>` / 已废弃”
- 新外部事实（含代码发现、网页调研）：先有 `raw/` 原始资料并建 source 页，再链到对应页
- 基于既有 wiki 的整理或推导：直接修订对应页，用脚注或链接溯源既有页
- 用户个人的经验 / 判断：可融入对应页，标注性质与日期，与有 raw 支撑的事实分开
- 修订已有页时按[章节](page-templates.md#写作规则)写入，同步更新过时的 `description`
- 归档、合并或拆分已有页按[章节](page-templates.md#生命周期与归档)执行
- 改完按[章节](#收尾)执行

## 收尾

所有正文编辑完成后统一执行：

- 改过正文的每页跑 `llmw wiki write touch <page>`
- 新建页或 `title` / `description` 有变的页跑 `llmw wiki write index add <page>`
- 记 `llmw wiki write log --op=query --title="<title>"`
- 跑 `llmw wiki lint`，本次改动的 finding 按[章节](lint-workflow.md#完成口径)处理
