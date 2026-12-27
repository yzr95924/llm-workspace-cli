# 摄取流程

把 `raw/` 资料消化成 source 页及必要的 entity / concept 页。默认 1 份 raw 对应 1 个
source 页，跨主题才拆。

## 准备

1. 读 wiki 根 `AGENTS.md`、`wiki/index.md`、`wiki/log.md` 最近约 30 行、`wiki/tags.md`
2. 跑 `llmw wiki ingest-diff --json`，按
   `untracked` / `log-only-no-source-page` 逐项处理；raw/ 下既有
   PDF、图片等非文本素材只有用户点名或另有清单时才逐个处理（新 PDF / 网页参考
   走下方导入流程）
3. 少于 3 份逐份处理；3 份及以上批处理；超过 20 份先按主题聚类，问用户先处理哪一簇
4. 单篇或少量文件且用户未给方向时，先确认主题、关注要点，以及是否需要额外单独建
   entity / concept 页（未明确建页要求时仅记录关注要点）；用户已给方向则直接执行
5. 新建页时先读 `wiki/tags.md` 选择既有 tag 或新增；新 tag 直接追加白名单，无需询问

## PDF 转 Markdown

1. 用户给出 PDF URL / 本地路径时，先导入为 raw Markdown（默认 docmind 转换器，
   公式 / 表格 / 页码齐全）：

   ```bash
   llmw wiki import-pdf --source=<PATH_OR_URL> [--slug=<slug>]
   ```

2. 正文行内数学更需要准确时加 `--converter-arg=--vlm`（docmind 增强链路，更慢更贵）；
   需要图片落地时加 `--images=keep`（默认 `--images=placeholder`，图片只留占位符）
3. 产物为 `raw/articles/<slug>.md`：正文可能带页锚点（转换器提供时）；来源、哈希、
   `converter`、`converter_version` 与转换器给出的 frontmatter 字段记录在 frontmatter。
   用户只要求导入或先读原文、暂未要求摄取时，停在导入完成，不建页、不改 index / log；
   明确要求摄取时再按普通 raw Markdown 走本流程
4. 转换器未安装 / 凭证缺失 / 接口失败时命令报错，不得静默降级。改用
   `--converter=docling` 走本地转换前，必须先告知用户失败原因与降级损失（会丢公式与图片）
   并取得明确确认；未经确认不得自行降级。确认后须在交付说明里写明使用了降级转换
5. 转换失败时保留现场并交付原因；不手工补写或改写转换正文，复杂 / 扫描 PDF 是否
   保留原件由用户裁定

## 网页参考快照导入

只归档用户明确要求沉淀、且最终结论实际采用的网页；普通查询不写 raw，也不堆砌检索 URL（见[章节](query-workflow.md#流程)）。

1. 先用 WebFetch 读取网页并判断价值，抓取格式用 `markdown` 或 `text`。同一 URL
   抓取多次时，记住本次要归档的那次调用
2. 在同一个 wiki 的 OpenCode session 内导入：

   ```bash
   llmw wiki import-web --source=<URL> [--slug=<slug>]
   ```

   CLI 从当前 session 的已完成 WebFetch 历史取结果，不重新请求网页；同一 URL
   有多个匹配时命令会拒绝并列出候选，需按候选的 `--tool-call-id=<ID>` 精确选择
3. 产物为 `raw/web/<slug>.md`，frontmatter 记录 `source_url`、抓取工具、抓取会话 /
   tool call ID、抓取 / 导入时间与正文哈希。它代表本次 WebFetch 返回内容，不保证
   网页全文；source 页的 `sources` 指向该文件，`url` 填同一 `source_url`
4. 找不到匹配调用、抓取格式非 markdown / text、或全文不可读取时停止；重新
   WebFetch 后再导入，不把模型改写内容或预览片段冒充 raw
5. 同一轮已完整读取该 WebFetch 结果时，可直接据此建 source 页，不重复读取刚导入
   的 raw；原先只看到预览或截断提示时，先补读 raw 再总结。source 页不得超出
   实际捕获内容下结论

## 处理

1. 完整读取本批 raw；PDF / 图片先 OCR 或视觉识别，列出跨文件重复出现的 entity /
   concept 候选
2. `log-only-no-source-page` 先查 `wiki/log.md` 对应条目、`wiki/index.md` 与搜索
   `wiki/`；确认页面确实缺失（非改名 / 归档）后按 untracked 走新建
3. 新建 source 页（页面规格见[章节](page-templates.md#source资料页)，写作规则见
   [章节](page-templates.md#写作规则)；slug 默认来自 raw 文件名）。命令模板：

   ```bash
   llmw wiki write new --type=source --slug=<s> --title=<t> --sources=raw/<p> --description=<d> --tags=<g>
   ```

4. 发现矛盾走[章节](page-templates.md#矛盾处理)；entity / concept 先搜索既有页，优先
   复用与追加已有页，新建严格按[章节](page-templates.md#生命周期与归档)门槛执行，
   不把单份资料的子机制顺手拆成新页
5. 新建 entity / concept 页后回看既有 source 页，补上应指向新页的交叉引用
6. 改完按[章节](#收尾)执行

## 重摄取

已有 raw 被用户更新，或用户给出新版文件时：

1. 定位引用该 raw 的 source 页，先读旧页
2. 同路径更新：原地增量更新对应章节，保留仍成立的内容与既有交叉链接
3. 新版独立文件：并存时标出版本演进；新替旧时按
   [章节](page-templates.md#生命周期与归档)归档旧页并建新 source 页
4. 仅当核心结论、数字或适用条件变化时，用 `grep` 找引用该页的下游内容页，同步修订
   或按[章节](page-templates.md#矛盾处理)处理
5. 改完按[章节](#收尾)执行

## 收尾

本流程中**所有正文编辑（含交叉引用追加）全部完成后**统一执行：

- 对本批改过正文的每页跑 `llmw wiki write touch <page>`
- 逐页跑 `llmw wiki write index add <page>`
- 写 log：单份用 `llmw wiki write log --op=ingest --title="<title>" --raw="raw/<path>"`；
  3 份及以上用 `llmw wiki write log --op=ingest --bulk --topic="<主题>" --count=<N>` 只记
  一条。external 目录源不传 `--raw`（该 flag 只接受文件）

## 验证

1. 重跑 `llmw wiki ingest-diff --json`：本次范围内、该命令
   可发现的文件不再待处理。顺延项与非文本素材的处理结果在交付说明列明
2. 跑 `llmw wiki lint`，本次改动的 finding 按[章节](lint-workflow.md#完成口径)处理
