# llmw — Wiki Workspace CLI

一个 workspace = 一个 git 仓，含多个 wiki 子目录。llmw 负责 wiki 创建、元数据与 OpenCode tmux 前端；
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
PDF 转 Markdown 的转换器独立安装与升级（默认 docmind，本地兜底 docling）：

```bash
./scripts/install_pdf_converters.sh              # 安装或升级全部
./scripts/install_pdf_converters.sh docmind      # 只处理 docmind；--reinstall 强制完整重装
```

运行脚本时会升级 docling，并从当前仓库重新同步 `llmw-docmind` / `llmw-docling`；
`import-pdf` 不会自动联网升级。docmind 需要环境变量
`ALIBABA_CLOUD_ACCESS_KEY_ID` / `ALIBABA_CLOUD_ACCESS_KEY_SECRET`；转换器未安装或凭证缺失
只影响 `import-pdf`，不影响 `llmw` 其余功能。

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
llmw wiki --name=llm-systems enter          # 启动 OpenCode tmux 前端
llmw wiki --name=llm-systems enter --dry-run  # 先看决策，不执行
llmw status
llmw wiki --name=llm-systems interrupt --yes  # 中断客户端当前 session 的执行
llmw wiki --name=llm-systems close --yes      # 只关闭 tmux 前端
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
| `llmw status [--json] [--tmux]` | 查看版本、tmux 前端及客户端关联的 OpenCode session；`--tmux` 只输出前端计数 |

### wiki 级

| 命令 | 作用 |
| --- | --- |
| `llmw wiki --name=NAME add [--topic=...] [--display-name=...] [--description=...] [--tag=TAG]... [--git]` | 新建 wiki；非 TTY 下 metadata flag 全必填；`--git` 为残留 flag（无实际作用；CLI 不碰 git，落盘后只打印手动 hint） |
| `llmw wiki --name=NAME remove [--purge] [--no-backup] [--yes\|-y]` | 移除 wiki；`--purge` 删子目录（默认备份到 `.llmw-trash/`）；`--no-backup` 跳过备份 |
| `llmw wiki rename --old=OLD --new=NEW [--json] [--quiet] [--yes\|-y]` | 重命名 wiki（目录 / workspace 索引 / metadata / 骨架头部 topic 全同步；活跃窗口硬阻挡，骨架手改需 `--yes` 确认覆盖） |
| `llmw wiki --name=NAME show [--json]` | 查看 wiki 详情（含 `format_version` / `format_status` / `target_format_version`） |
| `llmw wiki --name=NAME config [get\|set\|unset] [KEY] [VALUE]` | 读写 `wiki_metadata.toml`；无参数进交互模式 |
| `llmw wiki --name=NAME enter [--dry-run] [--new-window] [--window-suffix=SUFFIX]` | 启动 OpenCode 前端：TTY 下原地接管当前窗口；非 TTY / `--new-window` 开成 tmux 窗口；启动前检查 format 版本，可安全升级时提示一键同步骨架 |
| `llmw wiki --name=NAME interrupt [--window-suffix=SUFFIX] [--yes\|-y]` | 中断客户端当前聚焦 session 的执行；保留窗口和 session，非 TTY 需要 `--yes` |
| `llmw wiki --name=NAME close [--window-suffix=SUFFIX] [--yes\|-y]` | 只关闭 tmux 前端；不调用 OpenCode interrupt/delete，非 TTY 需要 `--yes` |
| `llmw wiki --name=NAME stop [--window-suffix=SUFFIX] [--yes\|-y]` | `close` 的兼容别名，不再表示中断后端任务 |
| `llmw wiki --path=DIR import-pdf --source=PATH_OR_URL [--slug=SLUG] [--converter=docmind\|docling] [--images=placeholder\|keep] [--converter-arg=TOKEN ...]` | PDF 转 Markdown 导入 `raw/articles/`（默认 docmind；`--images=keep` 把图片搬到 `raw/assets/`，默认占位符；`--converter-arg` 原样透传给转换器，如 docmind 的 `--converter-arg=--vlm`）；原 PDF 不入 wiki；同一 PDF 不重复导入 |
| `llmw wiki --path=DIR import-web --source=URL [--slug=SLUG]` | 把当前 OpenCode session 中唯一匹配 URL 的已完成 WebFetch 结果导入 `raw/web/`；不重新请求网页，多个匹配需改用 `--tool-call-id` |
| `llmw wiki --path=DIR import-web --tool-call-id=ID [--slug=SLUG]` | 按 WebFetch tool call ID 精确导入；session 缺省读 `$OPENCODE_SESSION_ID`，也可传 `--session-id=ID` |

### PDF 转换器契约

`import-pdf` 通过外部命令转换：`docmind` → `llmw-docmind`（`tools/docmind/`），
`docling` → `llmw-docling`（`tools/docling/`，包装 `docling convert`）。

- 调用：`<cmd> <pdf-path> --out-dir=DIR [透传的 --converter-arg 参数…]`
- 产物：`DIR/body.md`（必需、非空）；`DIR/meta.json`（可选：`version` 记 `converter_version`，
  `stats` 进 `--json` 报告，`frontmatter` 键值追加进 raw frontmatter）
- 正文图片用纯文件名引用（`![x](fig-001.png)`），文件放 `DIR` 下；页锚点由转换器写进正文
- 退出码：0 成功；1 输入/环境错误（llmw 退出 1）；其它非 0 = 转换失败（llmw 退出 2）；均不落半成品
- stdout/stderr 直接透传；转换器只写 `DIR`，写 `raw/` 由 llmw 完成
- `meta.json` 缺 `version` 时，llmw 用 `<cmd> --version` 首行作为 `converter_version`

### agent CLI 配置（`wiki enter` 的 backend）

`enter_cli`（`llmw config` 设置，存 `workspace_local.toml`，gitignored / 主机相关）决定
`wiki enter` 用哪个 agent CLI。当前仅支持 `opencode`（默认），以 wiki 根为工作目录，
AGENTS.md 由 agent 原生加载：

| `enter_cli` | 命令 |
| --- | --- |
| `opencode`（默认） | `opencode <wiki>` |

`llmw config unset enter_cli` 回退默认。

### OpenCode server 与前端

OpenCode V2 默认使用共享 background service 持有 session 和执行状态；llmw 不启动或监管
`opencode serve`，也不在窗口与 session 之间保存固定映射。`wiki enter` 只启动
`opencode <wiki>`，创建、切换和恢复 session 都在 OpenCode 内完成。

`wiki enter` 会为本次启动注入 OpenCode CLI 设置 `tabs.scope=cwd` 和 `session.new_location=launch`：
tabs 按 wiki 目录分开，新建 session 回到 wiki 根；尚未保存 `/sessions` 范围偏好时，`/sessions` 默认只列
当前目录。注入会合并已有的 `OPENCODE_CLI_CONFIG_CONTENT`，不修改全局 `cli.json`。如果用户之前在
`/sessions` 里选择过“全部项目”，该持久化偏好优先，需要按 `Ctrl+A` 切回当前目录。这是工作流作用域，
不是硬隔离；`/open`、精确 sessionID 仍可访问外部 session。

在 llmw workspace 的 location 首次加载时，server 插件还会确保一个 `Wiki Hub — <workspace目录名>` session，
目录固定为 workspace 根。Hub 使用固定 session ID 和 `metadata.llmw.role="wiki-hub"`，专用提示词只注入该
session；插件重载不会重复创建。这是“CLI 不自动创建 session”原则的例外，wiki 目标 session 仍在用户明确
要求后按需准备。

Hub 提供 `llmw_wiki_list` 和 `llmw_wiki_prepare` 两个工具，分别读取 wiki 注册表和准备目标 session；不会向
目标 session 发送任务。官方 OpenCode Mobile 不依赖 deep link 或自动切换：Hub 返回准确的标题和 sessionID，
Mobile 把回复里的 sessionID 渲染成可点击的会话引用，点击即进入目标会话，也可在 Sessions 中按标题打开。
首次使用前需加载一次 workspace 内的 location（例如运行一次 `wiki enter` 或在 Mobile 打开已有 wiki session）；
仅启动 OpenCode server 不会提前创建 Hub。

`llmw-wiki` 包含 server 插件与 TUI 插件：

- server 插件给来源于 llmw wiki 的 session 标题加 `[wiki名]` 前缀（前缀后带一个空格），并维护
  `metadata.llmw`；存量标题默认只预览，确认后用 `llmw-wiki-sync --apply` 回写。wiki location 的
  `context` hook 会动态提醒 session 在内容操作前加载 `yzr-llm-wiki-management` skill。
- TUI 插件把客户端当前 session 和已打开 tabs 写入所在 tmux 窗口的
  `@llmw_opencode_client`；该标签是临时报告，不是持久 session 账本。
- 非 llmw 窗口不会被 TUI 插件打标；插件未加载或尚未上报时，`status` 显示 `unreported`。

`llmw status` 分三部分展示：

- `VERSIONS`：当前 CLI 版本与 skill 支持的 Wiki Format 版本；后者可与 wiki 根 `AGENTS.md` 的
  `Wiki Format 版本` 比较，落后时走 format 升级流程
- `FRONTENDS`：tmux 窗口及其 `open/shell/dead` 状态，不再从屏幕文本推断 agent 状态。
- `OPENCODE SESSIONS`：每个客户端当前聚焦和已打开的 session；执行状态来自 server API。
  客户端切到其他项目时标记 `external` 并显示实际目录。

`--json` 输出 `cli_version`、`wiki_format_version`、`frontends`、`sessions` 和 `server_error`
五个字段。server 查询失败时仍保留 tmux 输出，session 标为 `unavailable`，命令退出码为 2。

### 启动模式（enter）/ 窗口模式（status / close）

`wiki enter` 在 TTY 下**原地启动**：当前 tmux 窗口改名为 `<wiki>-<suffix>`（suffix 默认 `main`）并打
`@llmw_*` 标，OpenCode TUI 作为子进程接管当前 pane；退出后撤标、恢复窗口名，退出码来自 TUI。
原地前端与窗口模式共用同一套标签，`status` / `close` / 复用跳转完全一致；`close` 对原地前端
走 `kill-window`（连 shell 一起关），想保留 shell 就在 OpenCode 内退出。tmux 外的终端原地启动没有
窗口可打标，`status` 不显示。

非 TTY（agent 的 bash 工具、脚本）或加 `--new-window` 时开成**当前 tmux session 的一个窗口**。不在 tmux 内时：
恰有一个可见 session 就直接开入其中，否则兜底 `llm_workspace` session + attach。窗口模式是 fire-and-forget
（窗口建成即返回 0）。**同名带标活窗（backend 相符）复用跳转，不存在则启动**；要同 wiki 并行多个前端
就传 `--window-suffix=SUFFIX`。

### format 版本门禁

- `ingest-diff` / `import-pdf` / `import-web` / `write` 执行前要求 wiki format 与当前 CLI 一致；
  落后、领先或无法解析时退出码 2 阻断执行（`upgrade` / `lint` / `check-fixtures` / `external` 等诊断与升级命令豁免）。
- `wiki enter` 启动前检查 format：落后且满足安全判据（无手改、无自定义段丢失、无骨架缺失、
  无 legacy 路径变更）时在 TTY 下询问是否先同步骨架再进入；有冲突或非 TTY 只告警不阻断。
- Wiki Hub 的 `llmw_wiki_prepare` 复用 `wiki show --json` 的 format 状态并提示非当前版本。
- `llmw wiki --path=DIR upgrade --json` dry-run 输出 `safe_auto_upgrade`、`safe_upgrade_reasons`
  与 `manual_notices`；桌面 `enter` 与会话内升级流程共用同一判据。

### 关闭与中断

- `close` 只关闭 tmux 前端，不调用 OpenCode interrupt/delete；session 历史保留，正在执行的任务由
  OpenCode server 继续。想停止当前生成或工具执行，使用 `interrupt` 或 OpenCode 原生中断。
- `interrupt` 只作用于客户端当前聚焦 session，不遍历后台 tabs。执行前校验 session 仍属于目标 wiki，
  并展示 sessionID/title 请求确认；非 TTY 必须 `--yes`。TUI 切换与标签刷新之间存在时间差，因此中断
  目标是最近一次上报的快照；需要精确指定目标时使用 OpenCode 原生 interrupt。
- `stop` 是 `close` 的兼容别名，不应再用于表达“终止后端任务”。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 用户错误（参数非法、wiki 不存在等） |
| 2 | 环境错误（byobu-tmux / agent CLI 不在 PATH 等） |
| 3 | 内部错误（未捕获异常） |

`wiki lint` 例外：0 = 干净，1 = 有 findings，2 = 运行错误（wiki 不存在等）。
`wiki enter` 原地启动时 llmw 等待 agent 退出并返回其退出码；交互确认中按 Ctrl-C 取消返回 130（其余情况见上表）。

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
