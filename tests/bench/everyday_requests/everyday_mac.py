"""A small simulated Mac for the everyday-requests bench.

It stands where the Freefall app's client would: it takes the brain's
`computer.commands`, changes its own state the way the Mac client would
(Background: `open` launches without coming to the front, and keys go to the
app last opened or clicked; Drive: `open` brings the app forward), answers
each command, and sends a new screen frame whose picture is a function of that
state. A command that changes nothing sends the same picture again (a
heartbeat), so the brain's "did the screen move" checks see what a real
screen would show. No real app, window, key or screen is touched.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import dataclass, field
from io import BytesIO

from PIL import Image

APPS = ("Finder", "Safari", "Calculator", "Mail", "TextEdit", "Notes")
FOLDERS = ("Downloads", "Documents", "Desktop")


def _calculate(keys: str) -> str | None:
    """What Calculator shows after `keys` then `=`: left to right, like its
    basic mode. None when the keys are not a sum."""
    parts = re.findall(r"\d+(?:\.\d+)?|[+\-*/x]", keys.replace(" ", ""))
    if not parts or "".join(parts) != keys.replace(" ", "") or not parts[0][0].isdigit():
        return None
    value = float(parts[0])
    for op, num in zip(parts[1::2], parts[2::2]):
        n = float(num)
        if op == "+":
            value += n
        elif op == "-":
            value -= n
        elif op in "*x":
            value *= n
        elif n == 0:
            return "Error"
        else:
            value /= n
    return str(int(value)) if value.is_integer() else str(value)


@dataclass
class FakeMac:
    front: str
    mode: str = "background"
    running: set[str] = field(default_factory=lambda: {"Finder"})
    # The app keys go to in Background mode (the Mac client's lastPID).
    key_app: str | None = None
    # Calculator: keys since the last result, and what the display shows.
    calc_input: str = ""
    calc_display: str = "0"
    # Safari's page: how far it is scrolled, its tab, its zoom, reloads.
    page_y: int = 0
    page_scrolls: bool = True
    tab: int = 1
    zoom: int = 0
    reloads: int = 0
    finder_window: str | None = None
    typed: dict[str, str] = field(default_factory=dict)
    opens: list[str] = field(default_factory=list)
    pressed: list[tuple[str, str]] = field(default_factory=list)  # (app, chord)
    lines: list[str] = field(default_factory=list)  # every command line the brain sent

    def __post_init__(self) -> None:
        self.running = set(self.running) | {self.front}

    # ------------------------------------------------------------ picture
    def state(self) -> tuple:
        return (
            self.front,
            tuple(sorted(self.running)),
            self.calc_display,
            self.page_y,
            self.tab,
            self.zoom,
            self.reloads,
            self.finder_window,
            tuple(sorted(self.typed.items())),
        )

    def jpeg(self) -> bytes:
        digest = hashlib.sha256(repr(self.state()).encode()).digest()
        buf = BytesIO()
        Image.new("RGB", (128, 96), tuple(digest[:3])).save(buf, "JPEG")
        return buf.getvalue()

    # ------------------------------------------------------------ commands
    def _app(self, name: str) -> str | None:
        for app in APPS:
            if app.lower() == name.strip().lower():
                return app
        return None

    def _keys_to(self) -> str:
        return self.key_app if self.mode == "background" and self.key_app else self.front

    def _calc_key(self, key: str) -> None:
        if key in ("=", "return", "enter"):
            self.calc_display = _calculate(self.calc_input) or self.calc_display
            self.calc_input = ""
            return
        if key in ("escape", "c"):
            self.calc_input, self.calc_display = "", "0"
            return
        if re.fullmatch(r"[0-9+\-*/.x]", key):
            self.calc_input += key
            shown = re.split(r"[+\-*/x]", self.calc_input)[-1]
            self.calc_display = shown or self.calc_display

    def _text(self, app: str, text: str) -> None:
        if app == "Calculator":
            for ch in text:
                self._calc_key(ch if ch != "\n" else "return")
        else:
            self.typed[app] = self.typed.get(app, "") + text

    def run(self, line: str) -> tuple[bool, str | None, dict]:
        """Apply one command line; (ok, error, observed)."""
        self.lines.append(line)
        verb, _, rest = line.partition(" ")
        observed: dict = {"via": "pid-events" if self.mode == "background" else "hid-events"}
        if verb == "open":
            name = shlex.split(rest)[0]
            if name in FOLDERS or name.lower() in {f.lower() for f in FOLDERS}:
                self.finder_window = name.capitalize()
                self.running.add("Finder")
                if self.mode == "drive":
                    self.front = "Finder"
                return True, None, {"via": "workspace", "open": "folder"}
            app = self._app(name)
            if app is None:
                return False, "open_not_found", {}
            self.opens.append(app)
            self.running.add(app)
            if self.mode == "drive":
                self.front = app
                return True, None, {"via": "workspace", "open": "app", "opened_app": app}
            self.key_app = app  # Background: keys go to the app just opened
            return True, None, {"via": "workspace", "open": "app"}
        if verb == "type":
            self._text(self._keys_to(), shlex.split(rest)[0])
            return True, None, observed
        if verb == "press":
            app = self._keys_to()
            self.pressed.append((app, rest))
            keys = rest.split("+")
            if app == "Calculator" and len(keys) == 1:
                for k in keys:
                    self._calc_key(k)
            elif app == "Safari":
                if rest in ("control+tab",):
                    self.tab += 1
                elif rest in ("control+shift+tab",):
                    self.tab = max(1, self.tab - 1)
                elif rest == "cmd+=":
                    self.zoom += 1
                elif rest == "cmd+-":
                    self.zoom -= 1
                elif rest == "cmd+r":
                    self.reloads += 1
            elif app == "TextEdit" and rest == "return":
                self._text(app, "\n")
            return True, None, observed
        if verb == "scroll":
            _, _, _, dy = (int(v) for v in rest.split()[:4])
            if self.front == "Safari" and self.page_scrolls:
                self.page_y = max(0, self.page_y + dy)
            return True, None, observed
        if verb in ("click", "double"):
            self.key_app = self.front
            return True, None, observed
        # say, done, note, wait, answer: nothing on screen changes here.
        return True, None, {"via": "noop"}
