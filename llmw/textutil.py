"""终端文本清洗：去掉 tmux / OpenCode 输出里的 ANSI 序列与控制字符。"""

import re
import unicodedata

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)


def sanitize_terminal_text(text: str) -> str:
    without_ansi = _ANSI_ESCAPE_RE.sub("", text)
    without_controls = "".join(
        " " if unicodedata.category(char) == "Cc" else char for char in without_ansi
    )
    return " ".join(without_controls.split())
