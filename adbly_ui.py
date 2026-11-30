from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import textwrap
from typing import Any, Callable

WINDOWS = os.name == "nt"
CANCEL = object()
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
DARK = "\033[38;5;240m"
GREY = "\033[38;5;245m"
LIGHT = "\033[38;5;250m"
RUST = "\033[38;5;173m"
RUST_DARK = "\033[38;5;131m"
SAND = "\033[38;5;179m"
WARN = "\033[38;5;167m"

BANNER = [
    "   █████╗  ██████╗  ██████╗  ██╗   ██╗   ██╗",
    "  ██╔══██╗ ██╔══██╗ ██╔══██╗ ╚██╗ ██╔╝   ██║",
    "  ███████║ ██║  ██║ ██████╔╝  ╚████╔╝    ██║",
    "  ██╔══██║ ██║  ██║ ██╔══██╗   ╚██╔╝     ██║",
    "  ██║  ██║ ██████╔╝ ██████╔╝    ██║      ██║",
    "  ╚═╝  ╚═╝ ╚═════╝  ╚═════╝     ╚═╝      ╚═╝",
]

KEYS = {
    "H": "UP",
    "P": "DOWN",
    "K": "LEFT",
    "M": "RIGHT",
    "G": "HOME",
    "O": "END",
    "S": "DELETE",
    "I": "PGUP",
    "Q": "PGDN",
}

if WINDOWS:
    import msvcrt
else:
    import termios
    import tty


def enable_ansi() -> None:
    if not WINDOWS:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004 | 0x0008)
        kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def visible_length(text: str) -> int:
    return len(ANSI.sub("", text))


def fit(text: str, width: int) -> str:
    length = visible_length(text)
    if length <= width:
        return text
    if width <= 1:
        return "…" + RESET
    result = ""
    count = 0
    index = 0
    while index < len(text):
        match = ANSI.match(text, index)
        if match:
            result += match.group(0)
            index = match.end()
            continue
        result += text[index]
        count += 1
        index += 1
        if count >= width - 1:
            break
    return result + "…" + RESET


def pad(text: str, width: int) -> str:
    length = visible_length(text)
    return text + " " * max(0, width - length)


def restore_screen() -> None:
    sys.stdout.write("\033[?25h\033[?1049l\033[0m")
    sys.stdout.flush()


def wrap_text(text: str, width: int) -> list[str]:
    result: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if not raw.strip():
            result.append("")
            continue
        result.extend(textwrap.wrap(raw, width=max(20, width), replace_whitespace=False, drop_whitespace=False) or [""])
    return result


def progress_bar(done: int, total: int, width: int = 34) -> str:
    if total <= 0:
        return f"{DIM}[{'?' * width}]{RESET}"
    ratio = max(0.0, min(1.0, done / total))
    filled = int(width * ratio)
    percent = int(ratio * 100)
    return f"{RUST}[{'█' * filled}{DARK}{'─' * (width - filled)}{RESET}{RUST}]{RESET} {percent:3d}%"


class UI:
    def __init__(self) -> None:
        enable_ansi()
        self.width = max(70, shutil.get_terminal_size((110, 32)).columns)
        sys.stdout.write("\033[?1049h")
        sys.stdout.flush()

    def clear(self) -> None:
        sys.stdout.write("\033[H\033[2J\033[3J\033[?25l")
        sys.stdout.flush()

    def show_cursor(self) -> None:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()

    def restore(self) -> None:
        restore_screen()

    def getch(self) -> str:
        if WINDOWS:
            first = msvcrt.getch()
            if first in (b"\x00", b"\xe0"):
                second = msvcrt.getch()
                key = second.decode("latin-1", "replace").upper()
                return KEYS.get(key, "EXT:" + key)
            if first == b"\x1b":
                return "ESC"
            if first == b"\r":
                return "ENTER"
            if first == b"\n":
                return "ENTER"
            if first == b"\x08":
                return "BACKSPACE"
            if first == b"\x7f":
                return "BACKSPACE"
            if first == b"\x03":
                raise KeyboardInterrupt
            try:
                return first.decode("utf-8")
            except UnicodeDecodeError:
                return first.decode("latin-1", "replace")
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            first = sys.stdin.buffer.read(1)
            if not first:
                return "ESC"
            if first == b"\x1b":
                second = sys.stdin.buffer.read(1)
                if second == b"[":
                    third = sys.stdin.buffer.read(1)
                    return KEYS.get(third.decode("latin-1", "replace").upper(), "EXT")
                return "ESC"
            if first in (b"\r", b"\n"):
                return "ENTER"
            if first in (b"\x7f", b"\x08"):
                return "BACKSPACE"
            if first == b"\x03":
                raise KeyboardInterrupt
            return first.decode("utf-8", "replace")
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    def banner(self) -> None:
        colors = [RUST_DARK, RUST, SAND, SAND, RUST, RUST_DARK]
        for color, line in zip(colors, BANNER):
            print(color + line + RESET)
        print(DIM + "  autonomous ADB control deck  •  scrcpy mirror core  •  v1.0" + RESET)
        print(DIM + "  " + "─" * min(self.width - 4, 74) + RESET)

    def status(self, active: str = "NO DEVICE", mode: str = "IDLE", extra: str = "") -> str:
        if "ACTIVE:" in active:
            return active
        left = f" {GREY}●{RESET} {DIM}ACTIVE:{RESET} {BOLD}{LIGHT}{active}{RESET}"
        middle = f" {DIM}MODE:{RESET} {RUST}{mode}{RESET}"
        right = f" {DIM}{extra}{RESET}" if extra else ""
        return fit(left + middle + right, self.width)

    def render(
        self,
        title: str,
        body: list[str],
        footer: list[str] | None = None,
        selected: int | None = None,
        subtitle: str = "",
        status: str | None = None,
        show_banner: bool = True,
    ) -> None:
        self.clear()
        if show_banner:
            self.banner()
        if status:
            print(self.status(status))
        print()
        print(f"{BOLD}{GREY}╭─ {title} " + "─" * max(2, self.width - len(title) - 5) + f"╮{RESET}")
        if subtitle:
            print(f"{GREY}│{RESET} {DIM}{pad(fit(subtitle, max(20, self.width - 3)), max(20, self.width - 3))}{RESET}{GREY}│{RESET}")
        content_width = max(20, self.width - 5)
        for index, line in enumerate(body):
            prefix = f"{RUST}│ ▸ {RESET}" if selected == index else f"{DARK}│   {RESET}"
            print(prefix + pad(fit(line, content_width), content_width) + f"{GREY}│{RESET}")
        print(f"{BOLD}{GREY}╰" + "─" * max(2, self.width - 2) + f"╯{RESET}")
        if footer:
            for line in footer:
                print(DIM + fit(line, self.width) + RESET)
        sys.stdout.flush()

    def boot(self, lines: list[str], title: str = "BOOT SEQUENCE") -> None:
        body = [line if line.startswith("\033") else f"{GREY}▸{RESET} {line}" for line in lines]
        self.render(title, body[-10:], ["Initializing contained tool folder...", "No admin rights required."], status="BOOTING")

    def menu(
        self,
        title: str,
        items: list[dict[str, Any]],
        subtitle: str = "",
        status: str | None = None,
        footer: list[str] | None = None,
        start: int = 0,
    ) -> Any:
        if not items:
            self.message(title, ["Nothing here."], status=status)
            return CANCEL
        selected = max(0, min(start, len(items) - 1))
        offset = 0
        max_rows = max(6, min(16, shutil.get_terminal_size((110, 32)).lines - 13))
        default_footer = [
            "↑↓/W-S move  •  Enter select  •  number jump  •  Esc/Q back",
        ]
        while True:
            visible = items[offset:offset + max_rows]
            body: list[str] = []
            for index, item in enumerate(visible):
                label = f"{RUST}{index + offset + 1:02d}{RESET}  {item.get('label', '')}"
                if item.get("value") or item.get("hint"):
                    hint = str(item.get("value") or item.get("hint"))
                    pad = max(1, self.width - 5 - visible_length(label) - visible_length(hint))
                    label += " " * pad + DIM + hint + RESET
                if item.get("disabled"):
                    label = DIM + label + RESET
                body.append(label)
            if offset > 0:
                body.insert(0, DIM + f"▲ {offset} more above" + RESET)
                if selected - offset >= 0:
                    pass
            if offset + max_rows < len(items):
                body.append(DIM + f"▼ {len(items) - offset - max_rows} more below" + RESET)
            selected_offset = selected - offset + (1 if offset > 0 else 0)
            self.render(title, body, footer or default_footer, selected=selected_offset, subtitle=subtitle, status=status)
            key = self.getch()
            if key in ("UP", "w", "W"):
                selected = max(0, selected - 1)
            elif key in ("DOWN", "s", "S"):
                selected = min(len(items) - 1, selected + 1)
            elif key == "PGUP":
                selected = max(0, selected - max_rows)
            elif key == "PGDN":
                selected = min(len(items) - 1, selected + max_rows)
            elif key in ("HOME", "g", "G"):
                selected = 0
            elif key in ("END",):
                selected = len(items) - 1
            elif key in ("ESC", "q", "Q", "BACKSPACE"):
                return CANCEL
            elif key in ("ENTER", " "):
                item = items[selected]
                if item.get("disabled"):
                    self.message("Locked", [item.get("label", ""), "This option is unavailable right now."], status=status)
                    continue
                action = item.get("action")
                return action() if callable(action) else action
            elif key.isdigit():
                number = int(key)
                if key == "0":
                    number = 10
                if 1 <= number <= len(items):
                    selected = number - 1
                    item = items[selected]
                    if not item.get("disabled"):
                        action = item.get("action")
                        return action() if callable(action) else action

            if offset > 0 and selected < offset:
                offset = selected
            elif offset > 0 and selected < offset + 1:
                offset = max(0, selected - 1)
            if selected >= offset + max_rows:
                offset = selected - max_rows + 1
            if offset > 0:
                offset = min(offset, max(0, len(items) - max_rows))

    def prompt(
        self,
        title: str,
        label: str,
        default: str = "",
        password: bool = False,
        status: str | None = None,
        validator: Callable[[str], str | None] | None = None,
    ) -> str | None:
        text = default
        cursor = len(text)
        error = ""
        while True:
            shown = "*" * len(text) if password else text
            rendered = shown[:cursor] + "▌" + shown[cursor:]
            body = [f"{DIM}{label}:{RESET}", "", f"  {LIGHT}{rendered}{RESET}"]
            if error:
                body.append("")
                body.append(f"{WARN}{error}{RESET}")
            self.render(title, body, ["Enter confirm  •  Esc cancel  •  ←→ move  •  Ctrl+U clear"], status=status)
            key = self.getch()
            error = ""
            if key == "ENTER":
                value = text.strip()
                if validator:
                    problem = validator(value)
                    if problem:
                        error = problem
                        continue
                return value
            if key in ("ESC",):
                return None
            if key == "BACKSPACE":
                if cursor > 0:
                    text = text[:cursor - 1] + text[cursor:]
                    cursor -= 1
            elif key == "DELETE":
                text = text[:cursor] + text[cursor + 1:]
            elif key in ("LEFT",):
                cursor = max(0, cursor - 1)
            elif key in ("RIGHT",):
                cursor = min(len(text), cursor + 1)
            elif key in ("HOME",):
                cursor = 0
            elif key in ("END",):
                cursor = len(text)
            elif key == "\x15":
                text = ""
                cursor = 0
            elif len(key) == 1 and ord(key) >= 32:
                text = text[:cursor] + key + text[cursor:]
                cursor += 1

    def confirm(self, title: str, question: str, status: str | None = None) -> bool:
        choice = self.menu(
            title,
            [
                {"label": "Yes", "action": True},
                {"label": "No", "action": False},
            ],
            subtitle=question,
            status=status,
        )
        return choice is True

    def message(self, title: str, lines: list[str], status: str | None = None, wait: bool = True) -> None:
        body: list[str] = []
        for line in lines:
            body.extend(wrap_text(str(line), self.width - 6))
        self.render(title, body[-18:], ["Press any key to continue..."] if wait else [], status=status)
        if wait:
            self.getch()

    def viewer(self, title: str, text: str, status: str | None = None, subtitle: str = "") -> None:
        lines = wrap_text(text, self.width - 6)
        index = 0
        max_rows = max(8, min(24, shutil.get_terminal_size((110, 32)).lines - 13))
        while True:
            visible = lines[index:index + max_rows]
            footer = [
                f"↑↓ scroll  •  PgUp/PgDn jump  •  Home/End  •  {index + 1}/{max(1, len(lines))} lines",
                "Q/Esc back",
            ]
            self.render(title, visible, footer, subtitle=subtitle, status=status)
            key = self.getch()
            if key in ("UP", "w", "W"):
                index = max(0, index - 1)
            elif key in ("DOWN", "s", "S", "ENTER", " "):
                index = min(max(0, len(lines) - max_rows), index + 1)
            elif key == "PGUP":
                index = max(0, index - max_rows)
            elif key == "PGDN":
                index = min(max(0, len(lines) - max_rows), index + max_rows)
            elif key in ("HOME", "g", "G"):
                index = 0
            elif key == "END":
                index = max(0, len(lines) - max_rows)
            elif key in ("ESC", "q", "Q", "BACKSPACE"):
                return

    def pause(self, message: str = "Press Enter to return...") -> None:
        print(f"\n{DIM}{message}{RESET}", end="", flush=True)
        self.show_cursor()
        self.getch()
