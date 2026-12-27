# llmw

llmw 是一个管理多个 wiki 的命令行工具。一个 workspace 对应一个 git 仓库，里面可以放多个 wiki 子目录。
llmw 负责创建和登记 wiki、维护元数据，以及启动和管理 OpenCode 的 tmux 前端。

wiki 内容的整理、检索和检查由同仓库的 [`yzr-llm-wiki-management`][wiki-skill] skill 负责。
这些操作都在 OpenCode 会话中完成。

[wiki-skill]: https://github.com/yzr95924/llm-workspace-cli/tree/master/yzr-llm-wiki-management

## 安装

需要 Python 3.12 及以上。使用 tmux 前端还需要 byobu 和 tmux 2.7 及以上；直接在普通终端里运行
`wiki enter` 不依赖 byobu。workspace 请放在本地磁盘，不要放在 NFS 上。

```bash
git clone https://github.com/yzr95924/llm-workspace-cli.git
cd llm-workspace-cli
./scripts/install.sh
```

安装脚本会生成 `~/.local/bin/llmw`，配置 PATH、shell 补全，以及 wiki skill 和 OpenCode 插件的链接。
装完重新加载对应的 shell 配置即可。卸载运行 `./scripts/uninstall.sh`，它只移除安装的入口和链接，
不删除仓库、workspace 数据或已有会话。

### PDF 转换器（可选）

`import-pdf` 需要单独的 PDF 转换器，默认使用 docmind，也可以使用本地运行的 docling。安装或升级转换器：

```bash
./scripts/install_pdf_converters.sh
./scripts/install_pdf_converters.sh docling
```

转换器安装脚本依赖 `uv`。docmind 需要设置 `ALIBABA_CLOUD_ACCESS_KEY_ID` 和
`ALIBABA_CLOUD_ACCESS_KEY_SECRET`；转换器缺失或凭证不全只影响 `import-pdf`。
详细选项见 `llmw wiki import-pdf --help`。

## 快速上手

初始化 workspace、创建第一个 wiki，查看状态后进入 OpenCode：

```bash
llmw init
llmw wiki --name=llm-systems add --topic="LLM Systems" \
  --display-name="LLM 系统研究" --description="跟踪 LLM 系统论文与博客" \
  --tag=research --tag=llm
llmw status
llmw wiki --name=llm-systems enter
```

带值参数必须写成 `--flag=VALUE`，用空格分隔会被拒绝。完整命令和参数以 `llmw --help`、
`llmw wiki --help` 及各子命令的 `--help` 为准。

## 日常使用

### 关闭和中断

`wiki enter` 会在当前终端打开 OpenCode；加 `--new-window` 会在 tmux 中新建窗口。
`close` 只关闭 tmux 前端窗口，不中断也不删除 OpenCode 会话，后台任务会继续运行。
要停止当前会话正在进行的生成或工具调用，用 `interrupt`；它只作用于客户端当前聚焦的会话，
执行前会请求确认，非交互调用需要加 `--yes`。

### OpenCode 中的行为

通过 `wiki enter` 启动时，OpenCode 的 tabs 按 wiki 目录分开。来自 wiki 的会话标题会自动带上
`[wiki名]` 前缀。首次加载 workspace 后会创建一个 Wiki Hub 会话，用来列出 wiki 并打开目标会话。
在 OpenCode Mobile 中，也可以点击 Hub 返回的会话链接进入。workspace 根 location 已加载时，删除
Hub 会重置为一个新的空 Hub；未加载时需等后续插件加载恢复。已有会话标题不会自动改写，
可用 `llmw-wiki-sync` 预览，确认后加 `--apply` 回写。更多细节见[插件说明](opencode/plugins/llmw-wiki/README.md)。

### 版本不一致时

写入、导入等操作要求 wiki 的 format 版本与当前 CLI 一致，不一致时会被阻断。
`wiki enter` 启动前会检查版本，可以安全升级时询问是否先同步骨架。
`upgrade` 默认只预演，确认后再用 `--apply` 写入。

## 开发

开发时可用 `pip install -e .` 安装，用 `python3 -m pytest -q` 跑测试。
CLI 实现在 `llmw/`，wiki 管理 skill 在 `yzr-llm-wiki-management/`，OpenCode 插件在 `opencode/plugins/llmw-wiki/`。
