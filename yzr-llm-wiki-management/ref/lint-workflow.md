# lint 体检

lint 不自动修复，只报告，修由用户 / agent 决定；机械检查走 `llmw wiki lint`，事实与
内容质量不在范围内。

```bash
llmw wiki lint
llmw wiki lint --explain=all
```

## 流程

1. 读 wiki 根 `AGENTS.md` 与 `wiki/index.md`，跑 lint
2. 遇 `wiki-format-version-stale` / `wiki-format-version-unparsed` 时走
   [章节](upgrade-workflow.md#流程)；
   `wiki-format-version-ahead` 不升级，告知用户更新 llmw
3. 语义巡检按定向范围深查，不默认全仓通扫：范围取用户指定的主题 / tag、
   `wiki/log.md` 近期活跃页及其直接关联页、涉及上述主题或页面的 comparison /
   synthesis 页；小 wiki 可通查，用户要求收敛体量或合并薄页时可定向查 entity / concept 页。重点查：
   - 同一对象多处描述矛盾且未标 `contested`，按
     [章节](page-templates.md#矛盾处理)处理
   - 正文提到已有概念但缺交叉引用，或对象达到建页阈值仍无独立页，阈值见
     [章节](page-templates.md#生命周期与归档)
   - 仅单一 source 支撑且与该 source 内容高度重合的 entity / concept 页，建议合并回
     对应 source 页或按[章节](page-templates.md#生命周期与归档)归档
   - 近义重叠页可建议合并；`wiki/index.md` 摘要与正文脱节；`wiki/tags.md` 标签过碎
     或近义需收敛
   - 多个 source 页的热门主题还没有 comparison / synthesis；已有 comparison /
     synthesis 漏掉同主题新 source 或结论已过期
   - 引用上游可变事实时按[章节](page-templates.md#写作规则)查漂移点
4. 报告按 error > warn > info 排列；问用户先修哪些，确认后补读 `wiki/log.md` 近 30 行
   再动手
5. 修复分支：用户选定的项修完重跑 `llmw wiki lint`，确认
   选定项消失即通过（不要求全 zero）。报告或修复均按 wiki 根 `AGENTS.md` 的写后同步条记
   `llmw wiki write log --op=lint --title="<巡检摘要>"`
6. report-only 分支（用户要求只报告）：报告后直接记 log（无 finding 也记），不修改
   任何内容页 / index / tags

## 完成口径

- error 级：选定的修复项必须消失，或有用户明确接受残留的记录
- warn 级：修或列为待办；不阻断交付
- info 级：常态提示，不要求清零
- 进程退出码 1 表示有 finding，不等同于本次巡检失败
- 内容写入后跑 lint：本次改动不引入 error 级 finding；本次新引入的 warn 顺手修掉或
  提醒用户；既有 finding 在交付说明列明，不要求本次修完
