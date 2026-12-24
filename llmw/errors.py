"""llmw 自定义异常 + 错误格式化"""

from typing import Optional


class LlmwError(Exception):
    """所有 CLI 异常的基类"""

    exit_code: int = 1
    user_message: str = ""

    def __init__(self, message: Optional[str] = None, hint: Optional[str] = None):
        self.message = message or self.user_message
        self.hint = hint
        super().__init__(self.message)


class WorkspaceNotFound(LlmwError):
    exit_code = 1
    user_message = "未找到 workspace 根"


class WorkspaceExists(LlmwError):
    exit_code = 1
    user_message = "目标路径已存在且非空"


class WikiNotFound(LlmwError):
    exit_code = 1
    user_message = "wiki 不在当前 workspace 中"


class WikiExists(LlmwError):
    exit_code = 1
    user_message = "wiki 名重复"


class WikiAlreadyInitialized(LlmwError):
    """目标目录已含 AGENTS.md 或 wiki/index.md,拒绝覆盖（骨架字节所有权不变量）"""

    exit_code = 1
    user_message = "wiki 目录已初始化"


class WikiDirMissing(LlmwError):
    exit_code = 1
    user_message = "wiki 子目录缺失"


class PurgeRequiresConfirmation(LlmwError):
    exit_code = 1
    user_message = "非 TTY 下 --purge 需要 --yes 确认"


class InvalidConfigKey(LlmwError):
    exit_code = 1
    user_message = "config KEY 不在白名单"


class KeyNotUnsettable(LlmwError):
    exit_code = 1
    user_message = "KEY 不可 unset"


class MissingRequiredFlag(LlmwError):
    exit_code = 1
    user_message = "非 TTY 下 metadata 字段缺 flag"


class SpaceFormNotAllowed(LlmwError):
    """CLI 参数风格约定: 带值 flag 必须 --flag=value, 不接受空格分隔的 --flag value"""

    exit_code = 1
    user_message = "参数风格不支持空格分隔"

    def __init__(self, token: str):
        super().__init__(
            message=f"参数风格不支持空格分隔: {token} <VALUE>",
            hint=f"请改用 = 连接: {token}=<VALUE>",
        )


class SchemaVersionUnsupported(LlmwError):
    exit_code = 1
    user_message = "schema_version 不被当前 CLI 支持"


class WikiMetadataCorrupt(LlmwError):
    """wiki_metadata.toml 结构不符 schema（必填字段缺失等）——exit 1 用户可修，不归内部错误。"""

    exit_code = 1
    user_message = "wiki_metadata.toml 损坏或不完整"


class WorkspaceMetadataCorrupt(LlmwError):
    """workspace.toml 结构不符 schema（wikis 表项缺 path 等）——exit 1 用户可修，不归内部错误。"""

    exit_code = 1
    user_message = "workspace.toml 损坏或不完整"


class LegacyTableCorrupt(LlmwError):
    """包内 legacy_paths.toml 损坏——升级不能静默跳过迁移。"""

    exit_code = 2
    user_message = "legacy_paths.toml 损坏"


class WikiFormatMismatch(LlmwError):
    """wiki format 与当前 CLI 不一致（落后 / 领先 / 无法解析）——内容操作命令拒绝执行。"""

    exit_code = 2
    user_message = "wiki format 版本与当前 CLI 不一致"


class InvalidWikiName(LlmwError):
    exit_code = 1
    user_message = "wiki 名格式非法"


class InvalidWindowSuffix(LlmwError):
    """enter / close / interrupt 的 --window-suffix 非法（窗口名拼接失败）。"""

    exit_code = 1
    user_message = "window suffix 非法"


class WindowBackendMismatch(LlmwError):
    """带标活窗的 @llmw_backend 与当前不符——复用会吞掉"切换 agent"意图，拒绝。"""

    exit_code = 1
    user_message = "窗口正在运行不同的 agent backend"


class NoMatchingWindow(LlmwError):
    """前端操作无候选窗口。"""

    exit_code = 1
    user_message = "没有匹配的 tmux 前端窗口"


class MultipleMatchingWindows(LlmwError):
    """前端操作候选 >1 且未给 --window-suffix 消歧。"""

    exit_code = 1
    user_message = "存在多个匹配的前端窗口，需要 --window-suffix 消歧"


class ConfirmationRequired(LlmwError):
    """非 TTY 下 close / interrupt 需要 --yes 确认。"""

    exit_code = 1
    user_message = "非 TTY 下该操作需要 --yes 确认"


class SessionNotReported(LlmwError):
    """前端没有可用的当前 OpenCode session 报告。"""

    exit_code = 1
    user_message = "客户端没有上报当前 OpenCode session"


class SessionOutsideWiki(LlmwError):
    """当前 session 已不属于目标 wiki。"""

    exit_code = 1
    user_message = "当前 OpenCode session 不属于目标 wiki"


class OpenCodeRequestFailed(LlmwError):
    """opencode api 调用失败或响应不符合 V2 契约。"""

    exit_code = 2
    user_message = "OpenCode server 请求失败"


class OpenCodeSessionNotFound(LlmwError):
    """server 明确返回 SessionNotFound。"""

    exit_code = 1
    user_message = "OpenCode session 不存在"


class WikiSessionActive(LlmwError):
    """rename 时旧名挂着带标窗口（含 dead 残留）——标签失联 + 窗内 agent 持旧 cwd，先 close 再改名。"""

    exit_code = 1
    user_message = "wiki 有打开的前端窗口，rename 需要先 close"


class RenameRequiresConfirmation(LlmwError):
    """rename 时 AGENTS.md 与指纹不符（手改过），重渲染覆盖需 --yes 确认（同 upgrade blocked_drift 口径）。"""

    exit_code = 1
    user_message = "AGENTS.md 存在手改偏差，rename 需要 --yes 确认覆盖"


class InvalidTagValue(LlmwError):
    exit_code = 1
    user_message = "tag 值非法"


class InvalidTopicValue(LlmwError):
    """topic 含双引号 / 反斜杠 / 控制字符时无法安全写入 quoted TOML 模板。"""

    exit_code = 1
    user_message = "topic 值非法"


class SkillMissing(LlmwError):
    exit_code = 2
    user_message = "CLI 包内资源缺失（templates 随包分发，完整安装即含）"


class SetupFailed(LlmwError):
    """wiki 初始化失败:模板缺失、渲染异常、atomic_write 失败等"""

    exit_code = 2
    user_message = "wiki 初始化失败"


class BackupFailed(LlmwError):
    """remove --purge 备份步骤失败（失败不动 wiki；--no-backup 可跳过备份直接删）。"""

    exit_code = 2
    user_message = "wiki 备份失败"


class AgentNotFound(LlmwError):
    exit_code = 2
    user_message = "agent CLI 不在 PATH"


class AgentLaunchFailed(LlmwError):
    """agent 子进程启动失败（可执行权限 / 文件消失等环境问题，非用户输入）。"""

    exit_code = 2
    user_message = "agent CLI 启动失败"


class InvalidAgentConfig(LlmwError):
    """agent 启动配置无法合并（如 OPENCODE_CLI_CONFIG_CONTENT 非法）。"""

    exit_code = 1
    user_message = "agent 启动配置无效"


class ByobuNotFound(LlmwError):
    exit_code = 2
    user_message = "byobu-tmux 不在 PATH"


class ByobuCommandFailed(LlmwError):
    exit_code = 2
    user_message = "byobu/tmux 命令执行失败"


class PdfDependencyMissing(LlmwError):
    """外部 docling 命令不可用——PDF 导入命令不可用，其余 CLI 功能不受影响。"""

    exit_code = 2
    user_message = "PDF 导入外部工具不可用"


class PdfImportFailed(LlmwError):
    """PDF 下载或转换器执行失败——不落半成品 raw 文件。"""

    exit_code = 2
    user_message = "PDF 导入失败"


class PdfImportRejected(LlmwError):
    """转换器拒绝输入（输入或环境错误，转换器退出码 1）——不落半成品 raw 文件。"""

    exit_code = 1
    user_message = "PDF 导入被拒绝"


class WebImportRejected(LlmwError):
    """网页参考快照导入前置条件不成立（session 不匹配、找不到调用、目标已存在等）。"""

    exit_code = 1
    user_message = "网页参考快照导入被拒绝"


class WebImportFailed(LlmwError):
    """WebFetch 历史结果不可读取或写入失败——不落半成品 raw 文件。"""

    exit_code = 2
    user_message = "网页参考快照导入失败"


class InternalError(LlmwError):
    exit_code = 3
    user_message = "未预期的内部错误"


def format_error(err: LlmwError, debug: bool = False) -> str:
    """渲染为 [llmw] error: ... / [llmw] hint: ... 格式"""
    lines = [f"[llmw] error: {err.message}"]
    if err.hint:
        lines.append(f"[llmw] hint: {err.hint}")
    if debug:
        import traceback

        lines.append("[llmw] traceback:")
        lines.append(traceback.format_exc())
    return "\n".join(lines)
