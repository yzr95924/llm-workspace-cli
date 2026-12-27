# AGENTS.md

本仓三件套：`llmw/`（CLI，管理 wiki 注册表与 OpenCode tmux 前端）、
`yzr-llm-wiki-management/`（SKILL，纯 markdown，同仓分发）与 `opencode/plugins/llmw-wiki/`
（OpenCode server 插件 + TUI 客户端报告 + 存量同步命令）。CLI 只管元数据、tmux 前端及显式的
OpenCode 查询/中断适配；wiki 内容的语义判断归 session 内的 skill / agent。命令写法以 CLI 的
`--help` 为准（由 `llmw.cli.build_parser()` 生成）；`README.md` 只保留入门说明，不维护完整命令表。

## 常用命令

```bash
python3 -m pytest -q                              # 全部测试；裸 `pytest` 在未 pip install -e . 时 import 不到 llmw
python3 -m pytest tests/test_wiki_rename.py -q    # 单文件；-k <关键词> 单测
ruff format --check . && ruff check .             # lint（CI 钉 ruff==0.15.20）
python3 -m llmw --help                            # 免安装直接跑 CLI
```

功能完整安装走 `./scripts/install.sh`（wrapper 内嵌仓库路径 + PYTHONPATH，不用 pip / venv）；`pip install -e .` 只服务开发 / CI。

## 改动后必跑的 gate（CI 同款，standalone 可直接跑）

| 改了什么 | 跑什么 |
| --- | --- |
| CLI 子命令 / flag / finding / reason 等枚举 / rule_ref / 语义断言豁免，或 SKILL 文本 | `python3 scripts/test/check_skill_cli_contract.py` |
| `llmw/content/templates/`（模板或 fixtures） | `python3 scripts/test/smoke_fixtures.py` |
| `opencode/plugins/llmw-wiki/` | 隔离 OpenCode 实例 smoke：TUI 客户端报告 + 实时事件 + `llmw-wiki-sync` 预览/应用 |
| `scripts/install.sh` / `uninstall.sh` | `bash scripts/test/test_install_uninstall.sh`（临时 HOME 隔离） |

## 架构红线与 SSOT

- **代码不创作内容语义**：确定性操作（骨架渲染 / 注册表变换 / 机械 scribe）全部收口在
  `llmw/content/`；`raw/`、`wiki/` 下的语义写入归 skill 在 session 内执行。受控导入例外：
  `raw/external/` 的 anchor + symlink、`import-pdf` 与 `import-web` 的 raw 快照写入。
- **单向约束**：SKILL 文本不引 CLI 包内符号（`llmw.content.xxx` / `module.SYMBOL` 形态），对 CLI 的感知以接口契约为限——
  只引命令名 / finding 名 / 输出字段值（如 ingest-diff 的 reason）；gate 面 9 判红。
- **OpenCode 插件写路径分离**：`llmw-wiki` server 插件只处理实时事件；TUI 插件只向 llmw tmux
  窗口写 `@llmw_opencode_client`，不改 session 标题。存量回写只经 `llmw-wiki-sync --apply` 显式执行，
  禁止插件启动或重连时自动修改存量标题。
- `@llmw_opencode_client` 是 TUI 客户端状态的临时投影，不是 session 账本；TUI 插件是报告值的唯一写入者，
  CLI 只清理旧值，不持久化其中的 sessionID，也不得从启动参数推断当前 session。标签名由 contract gate 钉住。
- 命令面 SSOT = `llmw.cli.build_parser()` 单一 argparse 树。**新增子命令须手动同步
  `completions/` 三件套**（bash / fish / zsh，`tests/test_completions_sync.py` 守护，
  历史漂移过数月）。
- 带值 flag 一律 `--flag=VALUE` 等号形式（CLI 全局拒绝空格分隔；文档中的示例同样要求）。
- 新增 agent backend 只改 `llmw/backends.py`（`BACKEND_ARGV` + backend env builder；`KNOWN_BACKENDS` 由 `BACKEND_ARGV` 派生）。
- finding 口径唯一入口 = `llmw wiki lint --explain`（注册表 `llmw/content/findings.py`）；skill prose 不得镜像 severity 清单。
- **运行时输出 = 契约面**：`--help` / stderr / findings `to_action` / plan 字段被 skill prose 信赖为自明（prose 不复述）；
  改这些文案 = 改契约，须同步 grep skill 侧"自明 / 按输出行动"依赖句。
- 元数据 toml 的 schema 校验全在 store 层（workspace / wiki 各自 store 的 validate）；manager 不重复校验。

## 架构边界与演进原则

三载体按传播成本分工（重 → 轻）；新规则 / 新功能放能承载它的最轻载体：

- `llmw/content/`：机械判定 + 行为常量 SSOT + 骨架字节所有权（发版全局生效）
- wiki 模板 + fixtures：常驻纪律内核 + 出生字节（改动 = format bump + 逐实例 upgrade）
- `yzr-llm-*/` skill：工作流 + 写页语义（改文档即生效，不碰实例字节）

演进判据：

1. 能机械判定的做成 lint / write，不写成文档规则
2. 强制值（改动影响代码行为）只存 CLI 常量；模板 / fixture 用 `{{占位符}}` 消费；skill 对值零感知——写路径走命令，
   带外手改读实例文件说明块；文档确需出现值必须 gate 钉住，禁止手抄
3. 建议值（不影响代码行为）留在文档并标“建议”，不得事后升级为 lint 检查
4. write 子命令三居一才加：格式多字段 / 滚动窗口类不变量 / 高频
5. 仅模板 / fixture 字节变才 bump `WIKI_FORMAT_VERSION`
6. 无法机器校验的跨载体断言登记 gate 豁免清单，禁止沉默的未钉住
7. 未钉住的跨载体重复无机械防线，靠人肉审计兜底：新增 / 改动子命令、报错文案、模板节后，对受影响 skill ref 逐段
   审计 vs 模板 / fixture 头部 / `--help` / 运行时输出，复述即删、改裸指针

## 工具链硬约束

- **Python 3.12 / 3.14 兼容是硬约束**：CI 矩阵 py3.12 + py3.14（官方容器）+ 全子模块
  import smoke。pytest 钉 `>=8,<9`。
- PDF 转 Markdown 走外部转换器命令（默认 `llmw-docmind`，本地兜底 `llmw-docling`；
  转换器契约见 `llmw/content/pdf_import.py`，安装 `scripts/install_pdf_converters.sh`）；
  `llmw` 环境零第三方依赖，CI 不装转换器；`tools/` 下的转换器是独立可安装包，
  不进 `llmw` 包 import 面。
- ruff 双配置并存是刻意的：根 = 默认规则（E4/E7/E9/F）+ target py312；
  `llmw/content/ruff.toml` 局部覆盖 = 120 行宽 + E/W/F/I/B/UP（约 6500 行既有代码，
  不 reflow；typing.List/Dict/Optional 旧风格保留，见该文件 ignore 注释）。
  `ruff format .` 会按文件就近选配置，别用手动根配置格式化 content 包。
- Markdown 行宽 ≤ 120（`.markdownlint.jsonc` MD013；表格 / 代码块豁免）。
- skill 目录（`yzr-llm-*/`）禁 `.py` 文件（CI find 判红）；确定性代码全归 `llmw/content/`。

## 跨会话记忆（索引）

<!-- 下方 @引用若未被自动展开（看不到正文），用 Read 工具读取 -->
@MEMORY/MEMORY.md
