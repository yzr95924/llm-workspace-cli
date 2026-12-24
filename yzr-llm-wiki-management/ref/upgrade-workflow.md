# format 升级

CLI `llmw wiki upgrade`：修骨架（四类所有权以 wiki 根 `AGENTS.md` 为准）；agent 负责
drift 裁定、fixtures 修复与语义合并。机械动作以 CLI 输出为准，本文只保留裁定规则。
升级期不调用 `llmw wiki write`、不追加 log，也不删除内容页（`wiki/` 下
entity/concept/source/comparison/synthesis 页）；index / log / tags / SCRIPTS.md 的
骨架段变化经 `--yes` 确认后可丢弃。

## 流程

1. 读 wiki 根 `AGENTS.md`、`wiki/index.md`、`wiki/log.md`
2. Dry-run：

   ```bash
   llmw wiki --path=<wiki-root> upgrade --json
   ```

   先看 `plan[].dropped_sections` 与 diff，再决定是否 apply
3. 有 diff（含 growth-graft）或 `dropped_sections` 时，`--apply` 不加
   `--yes` 会停在 `blocked_drift`。仅当 dry-run JSON 的 `safe_auto_upgrade` 为
   `true` 时可直接 `--apply --yes`；为 `false` 时按 `safe_upgrade_reasons` 与
   `manual_notices` 呈用户裁定，不自行改骨架
4. `--apply --json` 输出终态，按终态收口：
   - `done`：完成
   - `verify_failed`：按 `verified.failures[]` 的 `id` / `file` / `expected` / `actual`
     逐项修；可单跑 `llmw wiki --path=<wiki-root> check-fixtures --json` 查看全部
     fixtures 检查项；修完复跑 `upgrade --apply --json`
   - `done_with_residue`：逐项读 `residue[].note`，用户裁定后修完复跑
   - `blocked_drift`：按 dry-run 的 `safe_upgrade_reasons` 重新裁定
   - `error`：读 `error` 与 `hint`；metadata 缺字段须修复，版本领先须更新 CLI；
     无法处理时报告用户，不 apply
5. 重复 H2 段（如 index 有两个 `## Concepts`）会以 `growth-graft-error` 阻断；
   须先人工合并段再 upgrade

## 手工迁移

旧实例的 `raw/discussions/` 不自动迁移：由用户执行（目标不存在时 `mv raw/discussions
discussions`；目标已存在时由用户合并内容后删旧目录）。合并后跑
`llmw wiki --path=<wiki-root> lint` 确认 `source-in-discussions` 消失，再
`grep -rn "raw/discussions" wiki/` 找出正文与 frontmatter 残留引用逐处更新或删除——
正文旧路径引用不在 lint 覆盖内，不能以 lint 绿灯为验收依据。

## 语义合并

- 同一链接出现多个 index 条目：保留信息最完整的一条，优先有 description、updated
  新的条目
- 同一 title 出现在多个路径：lint 报 `duplicate-title`，由用户裁定是实体重命名还是
  概念拆页
- 老 wiki 缺标准类别：按 `llmw wiki check-fixtures` 给出的缺失项补 H2，并在新段加
  `<!-- agent: TODO 归类旧页 -->` 提醒后续归类
