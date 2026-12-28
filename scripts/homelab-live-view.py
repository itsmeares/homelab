#!/usr/bin/env python3

from __future__ import annotations

import curses
import math
import os
import re
import subprocess
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor

ANSI_RE = re.compile(r"\x1b\[([0-9;]*)m")
COLOR_PAIRS: dict[int, int] = {}


def initialise_colors() -> None:
    if not curses.has_colors():
        return

    curses.start_color()

    try:
        curses.use_default_colors()
    except curses.error:
        pass

    definitions = {
        31: curses.COLOR_RED,
        32: curses.COLOR_GREEN,
        33: curses.COLOR_YELLOW,
        36: curses.COLOR_CYAN,
        37: curses.COLOR_WHITE,
        90: curses.COLOR_WHITE,
    }

    for pair_number, (ansi_code, color) in enumerate(
        definitions.items(),
        start=1,
    ):
        try:
            curses.init_pair(pair_number, color, -1)
            COLOR_PAIRS[ansi_code] = pair_number
        except curses.error:
            continue


def style_attribute(
    foreground: int | None,
    bold: bool,
    dim: bool,
) -> int:
    attribute = curses.A_NORMAL

    if foreground in COLOR_PAIRS:
        attribute |= curses.color_pair(COLOR_PAIRS[foreground])

    if bold:
        attribute |= curses.A_BOLD

    if dim:
        attribute |= curses.A_DIM

    return attribute


def styled_segments(line: str):
    foreground: int | None = None
    bold = False
    dim = False
    position = 0

    for match in ANSI_RE.finditer(line):
        if match.start() > position:
            yield (
                line[position:match.start()].replace("\t", "    "),
                style_attribute(foreground, bold, dim),
            )

        raw_codes = match.group(1)
        codes = [0] if raw_codes == "" else [
            int(value) if value else 0
            for value in raw_codes.split(";")
        ]

        for code in codes:
            if code == 0:
                foreground = None
                bold = False
                dim = False
            elif code == 1:
                bold = True
            elif code == 2:
                dim = True
            elif code == 22:
                bold = False
                dim = False
            elif code == 39:
                foreground = None
            elif code in COLOR_PAIRS:
                foreground = code

        position = match.end()

    if position < len(line):
        yield (
            line[position:].replace("\t", "    "),
            style_attribute(foreground, bold, dim),
        )


def run_command(command: list[str]) -> list[str]:
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
            env=os.environ.copy(),
        )
    except Exception as exc:
        return [f"Command failed: {exc}"]

    output = result.stdout.rstrip("\n")

    if not output:
        if result.returncode == 0:
            return ["(no output)"]

        return [f"Command exited with status {result.returncode}"]

    lines = output.splitlines()

    if result.returncode != 0:
        lines.extend([
            "",
            f"Command exited with status {result.returncode}",
        ])

    return lines


def draw_line(
    screen,
    row: int,
    raw_line: str,
    width: int,
) -> None:
    column = 0

    for text, attribute in styled_segments(raw_line):
        if column >= width:
            break

        remaining = width - column

        try:
            screen.addnstr(
                row,
                column,
                text,
                remaining,
                attribute,
            )
        except curses.error:
            pass

        column += min(len(text), remaining)


def is_watched() -> bool:
    """False while no one has this tmux window open: a refresh costs Docker a lot."""
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return True
    try:
        state = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane,
             "#{session_attached} #{window_active}"],
            capture_output=True, text=True, timeout=2,
        ).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return True
    return len(state) != 2 or (state[0] != "0" and state[1] == "1")


def dashboard(
    screen,
    interval: float,
    command: list[str],
) -> None:
    try:
        curses.curs_set(0)
    except curses.error:
        pass

    screen.keypad(True)
    screen.timeout(100)

    try:
        curses.set_escdelay(300)
    except (AttributeError, curses.error):
        pass

    curses.mousemask(curses.ALL_MOUSE_EVENTS)
    curses.mouseinterval(0)

    initialise_colors()

    lines = ["Loading dashboard…"]
    top_line = 0

    executor = ThreadPoolExecutor(max_workers=1)
    future: Future[list[str]] | None = None
    next_refresh = time.monotonic()

    try:
        while True:
            now = time.monotonic()

            if future is not None and future.done():
                try:
                    lines = future.result()
                except Exception as exc:
                    lines = [f"Dashboard refresh failed: {exc}"]

                future = None

            if future is None and now >= next_refresh:
                if is_watched():
                    future = executor.submit(run_command, command)

                next_refresh += interval

                if next_refresh <= now:
                    missed = (
                        math.floor(
                            (now - next_refresh) / interval
                        )
                        + 1
                    )
                    next_refresh += missed * interval

            height, width = screen.getmaxyx()
            content_height = max(1, height - 1)
            content_width = max(1, width - 1)
            max_top = max(0, len(lines) - content_height)

            top_line = max(0, min(top_line, max_top))

            key = screen.getch()

            if key == curses.KEY_MOUSE:
                try:
                    _, _, _, _, button_state = curses.getmouse()
                except curses.error:
                    button_state = 0

                wheel_up = getattr(
                    curses,
                    "BUTTON4_PRESSED",
                    0,
                )
                wheel_down = getattr(
                    curses,
                    "BUTTON5_PRESSED",
                    0,
                )

                if wheel_up and button_state & wheel_up:
                    top_line = max(0, top_line - 3)
                elif wheel_down and button_state & wheel_down:
                    top_line = min(max_top, top_line + 3)

            elif key in (curses.KEY_UP, ord("k")):
                top_line = max(0, top_line - 1)

            elif key in (curses.KEY_PPAGE, ord("u")):
                top_line = max(0, top_line - content_height)

            elif key in (curses.KEY_DOWN, ord("j")):
                top_line = min(max_top, top_line + 1)

            elif key in (curses.KEY_NPAGE, ord("d")):
                top_line = min(max_top, top_line + content_height)

            elif key == curses.KEY_HOME:
                top_line = 0

            elif key == curses.KEY_END:
                top_line = max_top

            screen.erase()

            visible_lines = lines[
                top_line:top_line + content_height
            ]

            for row, line in enumerate(visible_lines):
                draw_line(
                    screen,
                    row,
                    line,
                    content_width,
                )

            remaining = max(
                0,
                math.ceil(next_refresh - time.monotonic()),
            )

            first_visible = top_line + 1 if lines else 0
            last_visible = min(
                len(lines),
                top_line + content_height,
            )

            left_footer = f"Auto refresh: {remaining}s"
            right_footer = (
                f"{first_visible}-{last_visible}/{len(lines)}"
            )

            spacing = max(
                1,
                content_width
                - len(left_footer)
                - len(right_footer),
            )

            footer = (
                left_footer
                + (" " * spacing)
                + right_footer
            )

            try:
                screen.addnstr(
                    height - 1,
                    0,
                    footer,
                    content_width,
                    curses.A_DIM,
                )
            except curses.error:
                pass

            screen.refresh()

    finally:
        executor.shutdown(
            wait=False,
            cancel_futures=True,
        )


def main() -> int:
    if len(sys.argv) < 3:
        print(
            "Usage: homelab-live-view.py "
            "INTERVAL COMMAND [ARGS...]",
            file=sys.stderr,
        )
        return 2

    try:
        interval = float(sys.argv[1])
    except ValueError:
        print("Invalid refresh interval.", file=sys.stderr)
        return 2

    if interval <= 0:
        print("Refresh interval must be positive.", file=sys.stderr)
        return 2

    command = sys.argv[2:]

    os.environ["ESCDELAY"] = "300"
    curses.wrapper(dashboard, interval, command)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
