"""Which AI apps on this computer have Bilinc in their MCP settings. ``bilinc doctor`` prints it.

Reads settings files only, changes nothing, sends nothing, and never returns a key, a header or an address.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    try:
        import tomli as tomllib
    except ModuleNotFoundError:  # incomplete source installs
        tomllib = None  # type: ignore[assignment]

_HOSTED = re.compile(r"https?://(?:[a-z0-9-]+\.)*bilinc\.space(?![a-z0-9.-])", re.IGNORECASE)
# bilinc, bilinc-mcp, bilinc.cloud_mcp, bilinc[mcp]==2.7, --from=bilinc; not a folder that is called Bilinc
_PACKAGE = re.compile(r"(?:--?[a-z-]+=)?bilinc(?:[-_.\[=<>~@!].*)?", re.IGNORECASE | re.DOTALL)
# A string that never closes runs to the end of the file: it is read once, not again from every quote in it.
_JSON_COMMENT = re.compile(r'"(?:\\.|[^"\\])*(?:"|\\?\Z)|//[^\n]*|/\*.*?(?:\*/|\Z)', re.DOTALL)
_JSON_COMMA = re.compile(r'"(?:\\.|[^"\\])*(?:"|\\?\Z)|,(?=\s{0,999}[\]}])', re.DOTALL)
_MAX_BYTES = 20_000_000  # ~/.claude.json grows to a few MB
_STATES = ("hosted", "local", "unreadable", "none")


def _app_files(home: Path, folder: Path) -> list[tuple[str, list[Path]]]:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    if sys.platform == "darwin":
        data = home / "Library" / "Application Support"
    elif sys.platform == "win32":
        data = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    else:
        data = config
    devin = (data if sys.platform == "win32" else config) / "devin"
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    copilot = Path(os.environ.get("COPILOT_HOME") or home / ".copilot")
    return [
        ("Claude Code", [home / ".claude.json", folder / ".mcp.json"]),
        ("Claude Desktop", [data / "Claude" / "claude_desktop_config.json"]),
        ("Codex", [codex / "config.toml", folder / ".codex" / "config.toml"]),
        ("Cursor", [home / ".cursor" / "mcp.json", folder / ".cursor" / "mcp.json"]),
        ("VS Code", [data / "Code" / "User" / "mcp.json", copilot / "mcp-config.json", folder / ".vscode" / "mcp.json"]),
        ("Gemini CLI", [home / ".gemini" / "settings.json", folder / ".gemini" / "settings.json"]),
        ("Antigravity", [home / ".gemini" / "config" / "mcp_config.json"]),
        ("OpenCode", [
            base / f"opencode.{kind}"
            for base in (config / "opencode", folder, folder / ".opencode")
            for kind in ("json", "jsonc")
        ]),
        ("Devin", [
            devin / "mcp_config.json",
            folder / ".devin" / "mcp_config.json",
            folder / ".devin" / "mcp_config.local.json",
        ]),
    ]


def _parse(path: Path, text: str) -> Any:
    if path.suffix == ".toml":
        if tomllib is None:
            raise ValueError("this Python cannot read TOML")
        return tomllib.loads(text)
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:  # several apps allow comments and a comma after the last item
        plain = _JSON_COMMENT.sub(lambda m: m[0] if m[0].startswith('"') else " ", text)
        return json.loads(_JSON_COMMA.sub(lambda m: m[0] if m[0].startswith('"') else "", plain))


def _names(value: Any) -> set[str]:
    return {name for name in value if isinstance(name, str)} if isinstance(value, list) else set()


def _servers(document: Any, folder: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    """The MCP servers of a settings file that are switched on."""
    if not isinstance(document, dict):
        return
    projects = document.get("projects")
    here = projects.get(str(folder)) if isinstance(projects, dict) else None  # ~/.claude.json has servers per folder
    here = here if isinstance(here, dict) else {}
    mcp = document.get("mcp")
    off = _names(here.get("disabledMcpServers"))
    if isinstance(mcp, dict):
        off |= _names(mcp.get("excluded"))
    for holder in (document, here):
        for kind in ("mcpServers", "servers", "mcp", "mcp_servers"):
            servers = holder.get(kind)
            for name, server in servers.items() if isinstance(servers, dict) else ():
                if name in off or not isinstance(server, dict):
                    continue
                if server.get("disabled") is not True and server.get("enabled") is not False:
                    yield str(name), server


def _reaches(name: str, server: dict[str, Any]) -> str:
    command = server.get("command")
    words = [str(word) for part in (command, server.get("args")) for word in (part if isinstance(part, list) else [part])]
    addresses = [str(server.get(key)) for key in ("url", "serverUrl", "httpUrl")]
    if any(_HOSTED.search(text) for text in (*addresses, *words)):
        return "hosted"
    if words:
        words[0] = re.split(r"[\\/]", words[0])[-1]  # the program may be written with its full path
    if command:
        words.append(name)  # a script of the user's own, under the name bilinc
    return "local" if any(_PACKAGE.fullmatch(word) for word in words) else "none"


def _read(path: Path, folder: Path) -> str | None:
    """One of ``_STATES``, or None when there is no such file."""
    try:
        with path.open("rb") as file:
            raw = file.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            return "unreadable"
        found = {_reaches(name, server) for name, server in _servers(_parse(path, raw.decode("utf-8-sig")), folder)}
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None
    except (OSError, ValueError, RecursionError):
        return "unreadable"
    return next((state for state in _STATES if state in found), "none")


def find_apps(home: Path | None = None, folder: Path | None = None) -> list[dict[str, str]]:
    """One row for each app with a settings file here: ``app``, ``bilinc`` and the ``file`` that says so."""
    try:
        home = home or Path.home()
    except RuntimeError:  # no home folder for this user
        return []
    try:
        folder = folder or Path.cwd()
    except OSError:  # the current folder was deleted
        folder = home
    rows = []
    for app, paths in _app_files(home, folder):
        found = [(state, path) for path in paths if (state := _read(path, folder)) is not None]
        if found:
            state, path = min(found, key=lambda item: _STATES.index(item[0]))
            shown = f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path)
            rows.append({"app": app, "bilinc": state, "file": shown})
    return rows


def next_step(rows: list[dict[str, str]]) -> str:
    states = {row["bilinc"] for row in rows}
    if states & {"hosted", "local"}:
        return "Run bilinc quicktest"
    seen = "Bilinc was not found in the settings that could be read" if "unreadable" in states else "No app here has Bilinc yet"
    return f"{seen}. Run bilinc mcp install, or open https://bilinc.space/start"
