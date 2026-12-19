"""Unified Agency shell: one Textual application, three workspaces (T02).

The shell owns navigation (one registry plus an explicit back stack) and one
shared status area. Workspaces are rendered inside this single App - a second
App is never mounted. No Brain, permission policy, pipeline or local runner is
constructed here: the legacy path keeps those, and the shell stays honest when
nothing is connected.

External text is rendered literally: terminal control sequences are stripped,
ordinary Unicode and newlines are kept, and Rich markup in the text is never
interpreted (it is passed as ``rich.text.Text``, never as a markup string).
"""

from __future__ import annotations

import re
from typing import Any, Final

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Header, Input, Static

from agency.ui.receipts import ReceiptBook

# The single navigation registry. Order is the Tab order and the display order.
WORKSPACES: Final[tuple[tuple[str, str, str], ...]] = (
    ("dashboard", "Dashboard", "f2"),
    ("butler", "Butler", "f3"),
    ("forge", "Forge", "f4"),
)
WORKSPACE_IDS: Final[tuple[str, ...]] = tuple(ws[0] for ws in WORKSPACES)
WORKSPACE_TITLES: Final[dict[str, str]] = {ws[0]: ws[1] for ws in WORKSPACES}

DISCONNECTED: Final = "disconnected - no local service configured"

MAX_STAGED_LINES: Final = 200
MAX_LINE_CHARS: Final = 2000

# Control sequences a terminal would interpret: CSI, OSC, two-char escapes
# and C0/C1 controls - except tab and newline, which are ordinary text.
_CONTROL = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI ... final byte
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL or ST
    r"|\x1b[@-Z\\-_]"  # two-character escapes
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"  # controls (keep \t \n; \r is stripped)
)


def safe_text(value: object) -> str:
    """Strip terminal control sequences; keep ordinary Unicode and newlines."""
    text = value if isinstance(value, str) else str(value)
    return _CONTROL.sub("", text)


def stage_literal(lines: list[str], text: str) -> list[str]:
    """Return a new bounded line list with ``text`` appended literally."""
    staged = list(lines)
    for line in safe_text(text).splitlines() or [""]:
        staged.append(line[:MAX_LINE_CHARS])
    return staged[-MAX_STAGED_LINES:]


def workspace_body(
    workspace_id: str, *, service_url: str = "", lines: tuple[str, ...] = ()
) -> Text:
    """Literal workspace content with an honest connection state."""
    state = DISCONNECTED if not service_url else f"not connected - {service_url}"
    body = [
        WORKSPACE_TITLES[workspace_id],
        "",
        state,
        "",
        "This workspace is a placeholder; nothing is running here.",
        *lines,
    ]
    return Text("\n".join(body))


def workspace_bar(current: str) -> Text:
    """Highlight the current workspace; the registry is the only source."""
    if current not in WORKSPACE_IDS:
        raise ValueError(f"unknown workspace {current!r}")
    return Text(
        " | ".join(
            f"[{'*' if ws_id == current else ' '}] {title}" for ws_id, title, _key in WORKSPACES
        )
    )


def help_text() -> str:
    keys = "  ".join(f"{key.upper()} {title}" for _id, title, key in WORKSPACES)
    return f"F1 Help  {keys}  Esc back  Tab/Shift+Tab focus  Ctrl+C quit"


COMMAND_HELP: Final = (
    "Commands: /status REF  /cancel REF  /recent  /help\n"
    "A cancel asks once more with the exact target; 'Stop requested' stays "
    "until the final state arrives."
)


class UnifiedShell(App[None]):
    """The one application every interactive entry can open."""

    TITLE = "Agency"
    SUB_TITLE = "unified shell"
    BINDINGS = [  # noqa: RUF012
        Binding("f1", "help", "Help"),
        Binding("f2", "open('dashboard')", "Dashboard"),
        Binding("f3", "open('butler')", "Butler"),
        Binding("f4", "open('forge')", "Forge"),
        Binding("escape", "back", "Back"),
        Binding("ctrl+c", "quit", "Quit"),
    ]
    CSS = """
    #workspace-bar { height: 1; }
    #workspace { height: 1fr; border: solid green; }
    #status { height: 1; color: yellow; }
    #composer { height: 3; }
    """

    def __init__(self, *, server_url: str = "") -> None:
        super().__init__()
        self.server_url = server_url.rstrip("/")
        self.current: str = WORKSPACE_IDS[0]
        self.stack: list[str] = []
        self.staged: dict[str, list[str]] = {}
        self.receipts = ReceiptBook()
        self._pending_cancel: str = ""

    # -- composition ----------------------------------------------------- #
    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="workspace-bar")
        yield Static(id="workspace")
        yield Static(id="status")
        yield Input(id="composer", placeholder="Type text to stage it locally (Enter)")
        yield Footer()

    def on_mount(self) -> None:
        self._render()
        self.query_one("#composer", Input).focus()

    # -- navigation ------------------------------------------------------ #
    @property
    def history(self) -> tuple[str, ...]:
        return tuple(self.stack)

    def open_workspace(self, workspace_id: str) -> None:
        if workspace_id not in WORKSPACE_IDS:
            raise ValueError(f"unknown workspace {workspace_id!r}")
        if workspace_id != self.current:
            self.stack.append(self.current)
            self.current = workspace_id
        self._render()

    def back(self) -> bool:
        if not self.stack:
            return False
        self.current = self.stack.pop()
        self._render()
        return True

    def action_open(self, workspace_id: str) -> None:
        self.open_workspace(workspace_id)

    async def action_back(self) -> None:
        if self.back():
            self.query_one("#composer", Input).focus()

    def action_help(self) -> None:
        self.query_one("#status", Static).update(Text(help_text()))

    # -- rendering ------------------------------------------------------- #
    @property
    def connection_state(self) -> str:
        return DISCONNECTED if not self.server_url else f"unverified service {self.server_url}"

    def _render(self) -> None:
        self.query_one("#workspace-bar", Static).update(workspace_bar(self.current))
        self.query_one("#workspace", Static).update(
            workspace_body(
                self.current,
                service_url=self.server_url,
                lines=tuple(self.staged.get(self.current, ())),
            )
        )
        self.query_one("#status", Static).update(
            Text(f"workspace={self.current}  history={len(self.stack)}  {self.connection_state}")
        )

    # -- input ----------------------------------------------------------- #
    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value
        event.input.clear()
        if not text.strip():
            return
        if text.lstrip().startswith("/"):
            # Commands run as background workers: the composer stays usable.
            self.run_worker(self._handle_command(text.strip()), exclusive=False)
            return
        # Literal staging only: no model, pipeline or runner is invoked.
        self.staged[self.current] = stage_literal(self.staged.get(self.current, []), text)
        self._render()

    # -- Butler view commands (T05) -------------------------------------- #
    def _view(self, request_id: str) -> Any:
        return next((v for v in self.receipts.recent() if v.request_id == request_id), None)

    def _say(self, text: str) -> None:
        self.staged[self.current] = stage_literal(self.staged.get(self.current, []), text)
        self._render()

    async def _handle_command(self, text: str) -> None:
        parts = text.split()
        command = parts[0].lower()
        ref = parts[1] if len(parts) > 1 else ""
        if command == "/help":
            self._say(COMMAND_HELP)
            return
        if command == "/recent":
            views = self.receipts.recent()
            self._say(
                "\n".join(
                    f"{v.request_id}  {v.label}  task={v.task_id or '-'}  "
                    f"agent={v.agent_name or '-'}"
                    for v in views
                )
                or "no recent requests for this profile"
            )
            return
        if command == "/status" and ref:
            view = self._view(ref)
            if view is None:
                self._say(f"unknown request {ref!r}")
                return
            self._say(
                f"{view.request_id}  {view.label}  task={view.task_id or '-'}  "
                f"agent={view.agent_name or '-'}  events={len(view.events)}"
            )
            return
        if command == "/cancel" and ref:
            view = self._view(ref)
            if view is None:
                self._say(f"unknown request {ref!r}")
                return
            if self._pending_cancel != ref:
                self._pending_cancel = ref
                self._say(
                    f"{self.receipts.confirm_cancel(ref)}  Run /cancel {ref} again to confirm."
                )
                return
            self._pending_cancel = ""
            self._say(self.receipts.request_cancel(ref, confirmed=True))
            return
        self._say(f"unknown command {command!r} - try /help")
