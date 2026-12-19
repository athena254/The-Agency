"""One launch request for every interactive entry point (T01).

``agency``, ``agency tui`` and ``forge`` all describe the same thing: open one
interactive application on a workspace, with an optional validated profile and
job target. This module owns that description so every entry point builds it
the same way.

The ``AGENCY_UNIFIED_TUI`` switch is a *rollout* control, never an
authorization decision: it only selects which shell an interactive entry
opens. It defaults to off until the cutover task (T13). Invalid switch values
are a configuration error, not "off".

A launch request never carries secrets: the server URL is validated to be a
plain http(s) origin without embedded credentials, and profile/job values are
bounded identifiers.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

SWITCH_ENV = "AGENCY_UNIFIED_TUI"

Workspace = Literal["agency", "forge"]

WORKSPACES: tuple[Workspace, ...] = ("agency", "forge")

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")

# Flags that belong to the legacy shells and are deliberately not carried
# into the unified interactive mode (T00 table: Breaking).
_REJECTED_FLAGS: dict[str, str] = {
    "-m": "--model",
    "--model": "--model",
    "-yolo": "--yolo",
    "--yolo": "--yolo",
}


class LaunchConfigError(ValueError):
    """Invalid unified launch configuration (switch, profile, job or URL)."""


@dataclass(frozen=True)
class LaunchRequest:
    """What one interactive entry asked for; contains no secrets."""

    workspace: Workspace = "agency"
    profile: str = ""
    job_target: str = ""
    server_url: str = ""

    def __post_init__(self) -> None:
        if self.workspace not in WORKSPACES:
            raise LaunchConfigError(f"unknown workspace {self.workspace!r}")
        for name in ("profile", "job_target"):
            value = getattr(self, name)
            if value and not _ID.fullmatch(value):
                raise LaunchConfigError(f"invalid {name} {value!r}")
        if self.server_url:
            parts = urlsplit(self.server_url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise LaunchConfigError(f"invalid server url {self.server_url!r}")
            if parts.username or parts.password:
                raise LaunchConfigError("server url must not carry credentials")


def unified_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Read the rollout switch; anything but 0/1/empty is a configuration error."""
    raw = (os.environ if env is None else env).get(SWITCH_ENV, "")
    if raw in ("", "0"):
        return False
    if raw == "1":
        return True
    raise LaunchConfigError(f"{SWITCH_ENV} must be 0 or 1, got {raw!r}")


def parse_launch_request(argv: Sequence[str], *, workspace: Workspace = "agency") -> LaunchRequest:
    """Parse the launch-relevant flags; rejected legacy flags never mutate env."""
    profile = ""
    job_target = ""
    server_url = ""
    args = list(argv)
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in _REJECTED_FLAGS:
            raise LaunchConfigError(
                f"{_REJECTED_FLAGS[arg]} is not supported in the unified interactive mode"
            )
        if arg in ("--profile", "--job", "-u", "--server-url"):
            if i + 1 >= len(args):
                raise LaunchConfigError(f"{arg} needs a value")
            value = args[i + 1]
            if arg == "--profile":
                profile = value
            elif arg == "--job":
                job_target = value
            else:
                server_url = value
            i += 2
            continue
        i += 1
    return LaunchRequest(
        workspace=workspace, profile=profile, job_target=job_target, server_url=server_url
    )


@dataclass(frozen=True)
class UnifiedApplication:
    """The one application a launch request opens."""

    request: LaunchRequest

    def run(self) -> None:
        """Open the app for the requested workspace.

        Interim until T02 extracts the unified shell: the existing app for the
        workspace is opened with no bypass flags, so the entry keeps working
        while the switch is on.
        """
        if self.request.workspace == "forge":
            from agency.tui.forge_app import run_forge_tui

            run_forge_tui(yolo=False, model=None, repo=".")
            return
        from agency.tui.agency_app import run_agency_tui

        kwargs: dict[str, str] = {}
        if self.request.server_url:
            kwargs["server_url"] = self.request.server_url
        run_agency_tui(yolo=False, **kwargs)


def create_application(request: LaunchRequest) -> UnifiedApplication:
    """Build the application exactly once for one validated request."""
    if not isinstance(request, LaunchRequest):
        raise TypeError("request must be a LaunchRequest")
    return UnifiedApplication(request=request)
