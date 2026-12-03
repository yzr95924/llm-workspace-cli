# llmw-wiki

OpenCode V2 server plugin：给来源于 llmw wiki 的 session 标题加上 `[wiki名] ` 前缀。

在 OpenCode 原生 `/sessions` 的全部项目视图中，wiki session 与普通项目 session 可以直接区分；
非 wiki session 的标题和 metadata 不会被修改。

## 行为

- 从 session 的 `location.directory` 向上查找最近的 `wiki_metadata.toml`，所在目录即 wiki 根。
- 前缀只包含 wiki 名，不包含 `main` 等客户端 suffix。
- `session.created` 与 `session.renamed`：保留 OpenCode 自动标题或用户标题，幂等补前缀。
- `session.moved`：移动到其他 wiki 时更换前缀；移出 wiki 时移除本插件写入的前缀。
- 事件流重连后只预览遗漏，不自动改写；存量回写必须显式执行 `llmw-wiki-sync --apply`。
- `metadata.llmw` 保存 `wiki`、`wikiRoot`、`prefix`，用于识别归属和移除旧前缀；其他 metadata 字段保留。

插件启动和重连不会修改存量 session，避免加载插件时未经确认批量改标题。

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
`uninstall.sh` 只删除指向本仓的 symlink 和生成的命令，不回滚已经修改过的标题。

## 当前边界

- wiki 改名后，旧 session 的目录和 metadata 仍指向旧 wiki；需要后续接入 `llmw wiki rename` 的存量 reconciler。
- metadata 采用读取、合并、写回；OpenCode API 没有原子合并，其他客户端同时写同一 session 的 metadata 时应避免并发。
- 插件不跟踪客户端连接，也不建立 wiki、客户端与 session 的固定绑定。
