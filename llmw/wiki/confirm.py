"""TTY yes/no confirmation shared by frontend and orphan cleanup commands."""


def prompt_yes_no(prompt: str) -> bool:
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        answer = "n"
    return answer in ("y", "yes")
