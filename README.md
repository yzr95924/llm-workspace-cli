# llmw — Wiki Workspace CLI

一个 workspace = 一个 git 仓，含多个 wiki 子目录。llmw 负责 wiki 创建、元数据与 session 启动；
wiki 内容（ingest / lint / query）由
[`yzr-llm-wiki-management`](https://github.com/yzr95924/llm-workspace-cli/tree/master/yzr-llm-wiki-management)
skill 在 session 内负责；跨 wiki / workspace 内容操作已退役（无宪法、无 skill）；workspace 根
`AGENTS.md` 只引入跨 wiki 共享 `MEMORY/`，不承载内容工作流；workspace 仅是 wiki 的 git 仓容器。
SKILL、CLI 与 OpenCode 插件 `llmw-wiki` **同仓**。

## 安装

```bash
git clone https://github.com/yzr95924/llm-workspace-cli.git
cd llm-workspace-cli
./scripts/install.sh
```

生成 `~/.local/bin/llmw`（wrapper 内嵌本仓库路径，用 `PYTHONPATH` 解析 `llmw` 包，**无需 pip/venv**）。
同时注册 PATH / completion（bash/fish/zsh 三套）、SKILL 的 symlink、OpenCode 插件 `llmw-wiki` 与
`llmw-wiki-sync`；装完 source 对应 shell rc 即可。Python 3.12+ 零第三方依赖。
PDF 转 Markdown 依赖外部 Docling 命令，一次性安装：
`uv tool install --python 3.12 docling`；不装也不影响 `llmw` 其余功能。

卸载（删 wrapper + PATH marker + completion + skill symlink + OpenCode 插件链接，**不删仓库、不删 workspace 数据、不回滚 session 标题**）：

```bash
./scripts/uninstall.sh
```

`pip install -e .` 只服务开发 / CI；功能完整安装只用 `install.sh`。运行期资源全部内建于 `llmw/content/`，wheel 声明 `package-data` 后独立可用。

## 快速上手

带值 flag 一律用 `--flag=VALUE`（空格分隔会被拒）；前缀缩写已禁用。bool flag 与位置参数不受影响。

```bash
llmw init
llmw wiki --name=llm-systems add --topic="LLM Systems" \
  --display-name="LLM 系统研究" --description="跟踪 LLM 系统论文与博客" \
  --tag=research --tag=llm
llmw wiki --name=llm-systems enter          # 启动 agent session
llmw wiki --name=llm-systems enter --dry-run  # 先看决策，不执行
llmw status
llmw wiki --name=llm-systems stop
llmw wiki --name=llm-systems remove --purge --yes
```

## 命令一览

全局 flag：`--workspace=PATH` / `--json` / `--debug` / `--quiet`/`-q`（子命令前后均可）。

### workspace 级

| 命令 | 作用 |
| --- | --- |
| `llmw init [--path=PATH]` | 初始化 workspace；默认 `~/yzr-llm-wiki-workspace`。已有 workspace 重跑只补缺失的共享记忆文件，不覆盖既有内容 |
| `llmw config [get\|set\|unset] [KEY] [VALUE]` | 读写 `workspace.toml` / `workspace_local.toml`；无参数 + TTY 进交互模式，非 TTY 打印字段列表 |
| `llmw list [--tag=TAG]...` | 列出 wiki（`--tag` 可重复，AND 关系）；GIT 列 = 整目录未提交状态（`dirty` / `clean` / `-` 非 git 或无法判定） |
| `llmw status [--json] [--tmux]` | 一屏查看所有运行中的 session（STATE/UPTIME/IDLE 列；workspace 被删 → 孤儿清理模式） |

### wiki 级

| 命令 | 作用 |
| --- | --- |
| `llmw wiki --name=NAME add [--topic=...] [--display-name=...] [--description=...] [--tag=TAG]... [--git]` | 新建 wiki；非 TTY 下 metadata flag 全必填；`--git` 为残留 flag（无实际作用；CLI 不碰 git，落盘后只打印手动 hint） |
| `llmw wiki --name=NAME remove [--purge] [--no-backup] [--yes\|-y]` | 移除 wiki；`--purge` 删子目录（默认备份到 `.llmw-trash/`）；`--no-backup` 跳过备份 |
| `llmw wiki rename --old=OLD --new=NEW [--json] [--quiet] [--yes\|-y]` | 重命名 wiki（目录 / workspace 索引 / metadata / 骨架头部 topic 全同步；活跃窗口硬阻挡，骨架手改需 `--yes` 确认覆盖） |
| `llmw wiki --name=NAME show [--json]` | 查看 wiki 详情 |
| `llmw wiki --name=NAME config [get\|set\|unset] [KEY] [VALUE]` | 读写 `wiki_metadata.toml`；无参数进交互模式 |
| `llmw wiki --name=NAME enter [--dry-run] [--new-window] [--window-suffix=SUFFIX]` | 启动 agent session（backend 见下）：TTY 下原地接管当前窗口；非 TTY / `--new-window` 开成 tmux 窗口 |
| `llmw wiki --name=NAME stop [--window-suffix=SUFFIX] [--yes\|-y]` | 终止该 wiki 的 agent 窗口 |
| `llmw wiki --path=DIR import-pdf --source=PATH_OR_URL [--slug=SLUG]` | PDF 转纯文本 Markdown 导入 `raw/articles/`（图片只留占位符）；原 PDF 不入 wiki |

### agent CLI 配置（`wiki enter` 的 backend）

`enter_cli`（`llmw config` 设置，存 `workspace_local.toml`，gitignored / 主机相关）决定
`wiki enter` 用哪个 agent CLI。当前仅支持 `opencode`（默认），以 wiki 根为工作目录，
AGENTS.md 由 agent 原生加载：

| `enter_cli` | 命令 |
| --- | --- |
| `opencode`（默认） | `opencode <wiki>` |

`llmw config unset enter_cli` 回退默认。

### OpenCode session 前缀

安装脚本会注册 `llmw-wiki` server 插件，新建、改名和移动的 wiki session 自动获得 `[wiki名] ` 前缀。
存量 session 默认只预览：`llmw-wiki-sync`；确认清单后用 `llmw-wiki-sync --apply` 回写。

### 启动模式（enter）/ 窗口模式（status / stop）

`wiki enter` 在 TTY 下**原地启动**：当前 tmux 窗口改名为 `<wiki>-<suffix>`（suffix 默认 `main`）并打
`@llmw_*` 标，agent 作为子进程接管当前 pane；退出后撤标、恢复窗口名，退出码来自 agent。原地 session
与窗口模式共用同一套标签，`status` / `stop` / 复用跳转完全一致；`stop` 对原地 session 走 `kill-window`
（连 shell 一起关），想保留 shell 就在 agent 内退出。tmux 外的终端原地启动没有窗口可打标，`status` 不显示。

非 TTY（agent 的 bash 工具、脚本）或加 `--new-window` 时开成**当前 tmux session 的一个窗口**。不在 tmux 内时：
恰有一个可见 session 就直接开入其中，否则兜底 `llm_workspace` session + attach。窗口模式是 fire-and-forget
（窗口建成即返回 0）。**同名带标活窗（backend 相符）复用跳转，不存在则启动**；要同 wiki 并行多个 session
就传 `--window-suffix=SUFFIX`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 用户错误（参数非法、wiki 不存在等） |
| 2 | 环境错误（byobu-tmux / agent CLI 不在 PATH 等） |
| 3 | 内部错误（未捕获异常） |

`wiki lint` 例外：0 = 干净，1 = 有 findings，2 = 运行错误（wiki 不存在等）。
`wiki enter` 原地启动时 llmw 等待 agent 退出并返回其退出码（其余情况见上表）。

## 注意事项

- 需 byobu（tmux backend）且 **tmux ≥ 2.7**（软性下限，本机实测 3.4）；tmux 外的终端里 `wiki enter` 原地启动不需要 byobu。
- **NFS 不安全**——原子写走 `tmp + fsync + rename`，本地文件系统（ext4 / APFS）安全。

## 仓库结构

- `llmw/` — Python 包：`cli.py` / `config.py` / `backends.py` / `errors.py` / `fsutil.py` +
  `content/` / `wiki/` / `workspace/` 子包（`content/` 为最大子包：模板 + 探测器 + fixtures +
  lint/write/upgrade 等内容层命令实现；可执行入口 = install.sh wrapper 或 `python -m llmw`）
- `scripts/` — install / uninstall 脚本及其集成测试
- `yzr-llm-wiki-management/` — SKILL（纯 markdown：SKILL.md + ref/；运行期模板与探测器已内建 `llmw/content/`，随仓分发）
- `doc/` / `tests/` — 设计文档 / pytest（CI 跑 ruff + pytest，py3.12 / py3.14）
