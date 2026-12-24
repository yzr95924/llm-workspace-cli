"""TTY yes/no confirmation shared by frontend and orphan cleanup commands."""

from typing import Optional


def prompt_yes_no(prompt: str) -> bool:
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        answer = "n"
    return answer in ("y", "yes")


def prompt_yes_no_default_yes(prompt: str) -> Optional[bool]:
    """TTY [Y/n] 确认：True=同意（回车默认）/ False=拒绝 / None=取消（Ctrl-C / EOF）。"""
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    return answer in ("", "y", "yes")


def prompt_pause(prompt: str) -> bool:
    """TTY 停顿确认：True=继续（任意输入）/ False=取消（Ctrl-C / EOF）。"""
    try:
        input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return True
