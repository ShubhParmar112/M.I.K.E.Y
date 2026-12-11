"""Executor tools with capability enforcement.

This module does not trust its caller (architecture 02 §7): every path and every
command is checked here, inside the sandbox process, regardless of what the core asked
for. Without `home` every path is confined to the workspace. With it, all of the
person's files are in reach except the ones `_protected` names, and whatever a write
replaces is kept.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from executor.documents import BINARY, READABLE, notebook, page_text, read_document, word
from executor.slides import slides

COMMAND_ALLOWLIST = {"git", "python", "py", "uv", "pip", "where", "whoami"}
MAX_FETCH_BYTES = 100_000
MAX_FILE_BYTES = 5_000_000  # below what one reply to the core can carry
MAX_DOCUMENT_BYTES = 300_000_000
COMMAND_TIMEOUT_S = 60

#: Keys and passwords. Never read: what is read can end up in a cloud model's context.
_SECRET_NAMES = re.compile(
    r"(?:^\.env(?:\..*)?|^id_(?:rsa|dsa|ecdsa|ed25519)|^credentials(?:\.\w+)?|^\.netrc|^\.git-credentials|"
    r"\.(?:pem|key|pfx|p12|ppk|kdbx))$", re.I,
)
#: Anything written here runs by itself later, or is the system's own.
_SYSTEM_DIRS = frozenset(
    {"windows", "program files", "program files (x86)", "programdata", "appdata", "$recycle.bin",
     "windowspowershell", "powershell"}
)


@dataclass
class ToolResult:
    ok: bool
    output: str
    tainted: bool = False  # content originates from an untrusted source


class CapabilityError(Exception):
    pass


class Tools:
    def __init__(self, workspace: Path, home: Path | None = None) -> None:
        self._workspace = workspace.resolve()
        self._home = home.resolve() if home else None
        self._read: tuple[tuple[Path, int, int], str] | None = None  # so part 2 of a scan is not read again
        self._workspace.mkdir(parents=True, exist_ok=True)

    # ---- confinement ----

    def _confine(self, raw: str) -> Path:
        # Windows-style separators and drive letters are treated as path syntax
        # on EVERY platform: "..\x" or "C:\x" must be an escape attempt on Linux
        # too, never a quirky filename inside the workspace.
        norm = raw.replace("\\", "/")
        if os.name != "nt" and re.match(r"^[A-Za-z]:($|/)", norm):
            raise CapabilityError(f"path escapes workspace: {raw}")
        candidate = Path(norm)
        candidate = (
            candidate.resolve() if candidate.is_absolute() else (self._workspace / norm).resolve()
        )
        if candidate != self._workspace and self._workspace not in candidate.parents:
            raise CapabilityError(f"path escapes workspace: {raw}")
        return candidate

    def _place(self, raw: str) -> Path:
        """Where `raw` is. "Desktop/a.txt" is on the person's desktop, "notes/a.txt" in the
        workspace."""
        if self._home is None:
            return self._confine(raw)
        from core.reach.files import at

        path = (at(raw, self._home) or self._workspace / raw.replace("\\", "/")).resolve()
        if path == self._workspace or self._workspace in path.parents:
            return path
        if why := self._protected(path):
            raise CapabilityError(f"{path} is {why}, which is off limits")
        return path

    def _protected(self, path: Path) -> str:
        """Why a path outside the workspace is out of reach, or ""."""
        if str(path).startswith(("\\\\", "//")):
            return "on another computer"
        if any(_SECRET_NAMES.search(part) for part in path.parts):
            return "a key or password file"
        inner = path.relative_to(self._home) if self._home and path.is_relative_to(self._home) else None
        parts = [p.lower() for p in (inner.parts if inner else path.parts[1:])]
        if _SYSTEM_DIRS & set(parts):
            return "part of Windows or an app's own data"
        if any(p.startswith(".") and p not in (".", "..") for p in parts[:-1]) or (
            parts and parts[-1].startswith(".") and path.is_dir()
        ):
            return "in a hidden settings folder"
        own = Path(__file__).resolve().parents[1]
        if path == own or own in path.parents:
            return "M.I.K.E.Y's own program"  # it must not be talked into editing its rules
        return ""

    def _keep(self, path: Path) -> str:
        """Put the old version aside before it is replaced."""
        if self._home is None or not path.is_file():
            return ""
        kept = self._workspace / "replaced" / f"{time.strftime('%Y%m%d-%H%M%S')} {path.name}"
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, kept)
        return f". The version before this is kept at {kept}"

    # ---- tools ----

    def fs_read(self, path: str, part: int = 1, size: int = 0) -> ToolResult:
        """The text of a file, or with `size` one part of it that long."""
        p = self._place(path)
        if not p.exists() and self._home and not Path(path).is_absolute():
            from core.reach.files import find, understand

            if found := find(understand(path), self._home):
                p = self._place(str(found))
        if not p.is_file():
            return ToolResult(False, f"not a file: {path}")
        # A file from outside can have been written by anybody.
        outside = self._workspace not in p.parents
        document = p.suffix.lower() in READABLE
        limit = MAX_DOCUMENT_BYTES if document else MAX_FILE_BYTES
        if p.stat().st_size > limit:
            return ToolResult(False, f"file exceeds {limit} bytes: {path}")
        if not document and p.suffix.lower() in BINARY:
            return ToolResult(False, f"{p.name} is not something I can read as text. Open it, "
                              "then read the screen.")
        version = (p, p.stat().st_mtime_ns, p.stat().st_size)
        if self._read and self._read[0] == version:
            text = self._read[1]
        else:
            text = read_document(p) if document else p.read_text(encoding="utf-8", errors="replace")
            if p.suffix.lower() == ".ipynb":
                text = notebook(text)
            self._read = (version, text)
        if document and not text:
            return ToolResult(False, f"{p.name} has no words in it that I can make out", tainted=outside)
        parts = max(1, -(-len(text) // size)) if size else 1
        if parts > 1:
            part = min(max(part, 1), parts)
            more = f" Part {part + 1} is next." if part < parts else " This is the last part."
            text = f"[{p.name}, part {part} of {parts}.{more}]\n\n{text[(part - 1) * size : part * size]}"
        return ToolResult(True, text, tainted=outside)

    def fs_write(self, path: str, content: str, append: bool = False) -> ToolResult:
        p = self._place(path)
        ending = p.suffix.lower()
        if ending in BINARY and ending != ".pptx":
            return ToolResult(
                False, f"I can't make a {ending} file. I can make .pptx, .docx, .txt, .md, .csv "
                "and other plain text files.",
            )
        append = append and p.is_file()
        if ending == ".pptx" and append:
            return ToolResult(
                False, "I can't add to a presentation. Read it, then write all of it again, "
                "under a new name unless I made it: its own design would be lost.",
            )
        try:
            deck = slides(content) if ending == ".pptx" else b""
        except ValueError as exc:
            return ToolResult(False, str(exc))
        kept = self._keep(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        if ending == ".pptx":
            data = deck
        elif ending == ".docx":
            data = word(content, p.read_bytes() if append else None)
        elif append:
            old = p.read_bytes()
            data = old + (b"" if not old or old.endswith(b"\n") else b"\n") + content.encode("utf-8")
        else:
            data = content.encode("utf-8")
        # Beside it first, then swapped in, so a full disk cannot leave half a file.
        part = p.with_name(p.name + ".part")
        try:
            part.write_bytes(data)
            os.replace(part, p)
        finally:
            part.unlink(missing_ok=True)
        where = p.relative_to(self._workspace) if self._workspace in p.parents else p
        did = "added" if append else "wrote"
        return ToolResult(True, f"{did} {len(content)} chars to {where}{kept}")

    def fs_list(self, path: str = ".") -> ToolResult:
        p = self._place(path)
        if not p.is_dir():
            return ToolResult(False, f"not a directory: {path}")
        entries = sorted(
            f"{'d' if e.is_dir() else 'f'} {e.name}" for e in p.iterdir()
        )
        return ToolResult(True, "\n".join(entries) or "(empty)")

    def run_command(self, command: list[str]) -> ToolResult:
        if not command:
            raise CapabilityError("empty command")
        binary = Path(command[0]).name.lower().removesuffix(".exe")
        if binary not in COMMAND_ALLOWLIST:
            raise CapabilityError(f"binary '{binary}' not in allowlist {sorted(COMMAND_ALLOWLIST)}")
        env = dict(os.environ, MIKEY_SANDBOXED="1")  # so mikey refuses to nest itself
        try:
            proc = subprocess.Popen(
                command,
                cwd=self._workspace,
                stdin=subprocess.DEVNULL,  # interactive children get EOF, not a hang
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                shell=False,
                env=env,
            )
        except FileNotFoundError:
            return ToolResult(False, f"binary not found: {command[0]}")
        try:
            stdout, stderr = proc.communicate(timeout=COMMAND_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self._kill_tree(proc)
            return ToolResult(
                False, f"command timed out after {COMMAND_TIMEOUT_S}s (process tree killed)"
            )
        out = (stdout or "") + (("\n" + stderr) if stderr else "")
        return ToolResult(proc.returncode == 0, out.strip() or f"(exit {proc.returncode})")

    @staticmethod
    def _kill_tree(proc: subprocess.Popen[str]) -> None:
        """Kill the child AND its descendants — on Windows, grandchildren keep
        pipes open and hang communicate() long past the timeout otherwise."""
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True, timeout=10,
                )
            else:
                proc.kill()
            proc.communicate(timeout=5)
        except Exception:
            pass

    def web_fetch(self, url: str) -> ToolResult:
        if not url.lower().startswith(("http://", "https://")):
            raise CapabilityError("only http(s) URLs allowed")
        try:
            with httpx.Client(
                follow_redirects=True, timeout=30.0,
                headers={"User-Agent": "Mozilla/5.0 (compatible; personal assistant)"},
                event_hooks={"request": [_public]},  # every redirect too
            ) as client:
                resp = client.get(url)
        except httpx.HTTPError as exc:
            return ToolResult(False, f"fetch failed: {exc}", tainted=True)
        text = resp.text
        if "html" in resp.headers.get("content-type", "").lower():
            text = page_text(text)
        if resp.is_error:
            text = f"the site answered {resp.status_code}\n{text}"
        elif not text.strip():
            return ToolResult(
                False, "the page is empty without a browser. Open it, then read the screen.",
                tainted=True,
            )
        return ToolResult(resp.is_success, text[:MAX_FETCH_BYTES], tainted=True)

    def call(self, name: str, arguments: dict[str, object]) -> ToolResult:
        try:
            match name:
                case "fs_read":
                    return self.fs_read(
                        str(arguments["path"]), int(str(arguments.get("part") or 1)),
                        int(str(arguments.get("size") or 0)),
                    )
                case "fs_write":
                    return self.fs_write(
                        str(arguments["path"]), str(arguments["content"]),
                        bool(arguments.get("append", False)),
                    )
                case "fs_list":
                    return self.fs_list(str(arguments.get("path", ".")))
                case "run_command":
                    cmd = arguments.get("command")
                    if not isinstance(cmd, list):
                        raise CapabilityError("command must be an argv array")
                    return self.run_command([str(c) for c in cmd])
                case "web_fetch":
                    return self.web_fetch(str(arguments["url"]))
                case _:
                    return ToolResult(False, f"unknown tool: {name}")
        except CapabilityError as exc:
            return ToolResult(False, f"capability violation: {exc}")
        except KeyError as exc:
            return ToolResult(False, f"missing argument: {exc}")
        except PermissionError as exc:
            return ToolResult(False, f"Windows would not allow it. If the file is open in an app, "
                              f"close it there first. ({exc})")
        except Exception as exc:  # a damaged document can fail in any way
            return ToolResult(False, f"could not do that: {type(exc).__name__}: {exc}")


def _public(request: httpx.Request) -> None:
    """Only the internet: a web page must not be able to send it into the home network."""
    host = request.url.host
    try:
        found = {str(info[4][0]).split("%")[0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return  # the request itself will say that there is no such site
    if any(not ipaddress.ip_address(address).is_global for address in found):
        raise CapabilityError(f"{host} is on this computer or the home network, not the web")
