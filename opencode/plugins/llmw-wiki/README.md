# llmw-wiki

OpenCode V2 插件包：server 插件维护 wiki session 标题并提供 Wiki Hub，TUI 插件报告客户端当前关联的 session。

在 OpenCode 原生 `/sessions` 的全部项目视图中，wiki session 与普通项目 session 可以直接区分；
非 wiki session 的标题和 metadata 不会被修改。

## 行为

- 从 session 的 `location.directory` 向上查找最近的 `wiki_metadata.toml`，所在目录即 wiki 根。
- 插件实例按 location 加载，事件流是 server 全量的：`session.created` / `session.renamed` 只由
  session 所在目录的实例处理；`session.moved` 移入 wiki 时由新目录对应的实例处理，移出 wiki 时
  由原所属 wiki location 的实例清理前缀与 metadata；重连预览也只检查本 location 的 session，
  避免多实例并发写竞争。
- 在 wiki location 的 `context` hook 注入轻提示：内容操作前加载 `yzr-llm-wiki-management` skill，
  并从 session 工作目录解析 wiki 根（不依赖 `LLM_WIKI_ROOT`）。
- 前缀只包含 wiki 名，不包含 `main` 等客户端 suffix。
- `session.created` 与 `session.renamed`：保留 OpenCode 自动标题或用户标题，幂等补前缀。
- `session.moved`：移动到其他 wiki 时更换前缀；移出 wiki 时移除本插件写入的前缀。
- 事件流重连后只预览遗漏，不自动改写；存量回写必须显式执行 `llmw-wiki-sync --apply`。
- `metadata.llmw` 保存 `wiki`、`wikiRoot`、`prefix`，用于识别归属和移除旧前缀；其他 metadata 字段保留。

除确保 Hub 及其 session 级 instruction 外，插件启动和重连不会修改其他存量 session，避免加载插件时未经确认批量改标题。
wiki location 的 skill 提示通过 `context` hook 动态注入 system prompt，不写指令条目或 session 数据。

## Wiki Hub

- 在 llmw workspace 的 location 加载时，按 workspace 规范化路径派生固定 session ID，确保一个
  `Wiki Hub — <workspace目录名>` session，目录固定为 workspace 根；同 ID 已存在时先校验归属，不接管其他 session。
- `metadata.llmw` 保存 `role="wiki-hub"` 和 `workspaceRoot`；现有标题同步和 `llmw-wiki-sync` 都跳过 Hub。
- workspace 根 location 已加载时，删除 Hub 会按固定 ID 重建一个空 Hub 并恢复 instruction，即“删除即重置”；
  旧消息不会恢复。根 location 未加载时不保证立即重建，后续 workspace 内插件加载时仍会按上述逻辑确保 Hub 存在。
- 专用提示词通过 session instruction entry `llmw-wiki-hub` 注入，只附着到 Hub；重载时内容不变则不重复写入。
- `llmw_wiki_list` 复用 `llmw list --json` 读取注册表；`llmw_wiki_prepare` 复用 `llmw wiki show --json` 校验路径，
  并透传 `formatStatus` / `formatNotice` 提示 wiki format 与 CLI 不一致。
- 两个工具只在 workspace 根 location 注册（Hub session 所在处）；子 wiki location 只确保 Hub session 存在。
- 准备目标 session 时，没有可用会话才新建；只有一个时返回该会话；多个时返回最近的根目录、未归档会话供选择。
  明确 `createNew` 时直接新建，指定 `sessionID` 时只校验并返回，不自动发送 prompt。
  新建 session 在创建时只写入 `metadata.llmw`，不预填标题，由首条消息的自动命名后经
  `session.renamed` 补前缀；生成前的空标题在工具输出中显示为 `New session`。
- 两个工具只在 Hub 可见和可调用；插件执行时再次校验 session、metadata 和 workspace 目录。
- 官方 OpenCode Mobile 会把 Hub 回复里的 sessionID 渲染成可点击的会话引用，点击即进入目标会话；也可以在
  Sessions 中按标题打开。不依赖 deep link、自动切换或任务代理。

插件依赖 OpenCode server 的 `PATH` 能找到 `llmw`。首次使用前需加载一次 workspace 内的 location（例如运行
`wiki enter` 或在 Mobile 打开已有 wiki session）；仅启动 server 不会提前创建 Hub。根 location 未加载时删除
Hub，需后续重新加载 workspace 内插件才能恢复。

## TUI 客户端报告

TUI 插件只处理带 `@llmw_wiki` 标记的 tmux 窗口：

- 从 `router.current()` 读取当前聚焦 session，从 `tabs.list()` 读取已打开 tabs。
- 将 `{"current":"ses_...","open":["ses_..."]}` 写入窗口的 `@llmw_opencode_client`。
- `/new`、`/sessions`、tab 切换和回 home 时更新报告；TUI 退出时撤除标签。
- 普通 OpenCode 窗口不写标签；插件直接调用 `tmux`，tmux 不可用或调用失败时记录 OpenCode 日志并停用
  报告，不影响 TUI。

该标签是临时投影，不建立 wiki、客户端与 session 的固定绑定。`llmw status` 读取后向 server 查询
执行状态；切到其他项目时标记 `external`。`llmw wiki --name=NAME interrupt` 使用当前 session 的快照，执行前校验
session 仍属于目标 wiki，不遍历后台 tabs。

## 存量 session

`./scripts/install.sh` 会同时安装插件和 `llmw-wiki-sync`。默认只输出预览 JSON：

```bash
llmw-wiki-sync
```

结果包含 `checked`、`planned`、`applied`、`failed`、`changes` 和 `errors`。
确认清单后执行回写；任一条失败时退出码为 1：

```bash
llmw-wiki-sync --apply
```

## 安装与卸载

安装、升级和卸载统一走仓库脚本，不单独维护插件安装步骤：

```bash
./scripts/install.sh
./scripts/uninstall.sh
```

`install.sh` 将本目录链接到 OpenCode 全局插件目录，并生成 `~/.local/bin/llmw-wiki-sync`。
`uninstall.sh` 只删除指向本仓的 symlink 和生成的命令，不回滚已经修改过的标题，也不删除 Hub 或 wiki session。

## 当前边界

- wiki 改名后，旧 session 的目录和 metadata 仍指向旧 wiki；需要后续接入 `llmw wiki rename` 的存量 reconciler。
- session 移出 wiki 时，若原所属 wiki location 的实例未加载，前缀清理顺延到 `llmw-wiki-sync --apply`；
  移入实例未加载的 wiki 时前缀更新同样顺延。
- metadata 采用读取、合并、写回；OpenCode API 没有原子合并，其他客户端同时写同一 session 的 metadata 时应避免并发。
- TUI 插件报告客户端当前状态，但不维护跨进程的 session 映射；标签缺失或格式无效时 CLI 显示
  `unreported`/`invalid`。报告是快照，可能过期，CLI 不从启动参数猜测。
- 报告标签是窗口级的：同一窗口开多个 TUI pane 时以最后一次写入为准，退出时只清理自己写入的值。
