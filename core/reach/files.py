"""The person's own files and folders: finding one by name, and opening it.

Nothing here reads a file. It appears on the screen, as if it had been double-clicked.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path

from core.reach.desktop import OpenResult, editor_command, open_in_editor

#: Where people keep things, in the order they are looked through.
FOLDERS = ("Downloads", "Desktop", "Documents", "Pictures", "Videos", "Music", "OneDrive")

#: Opening one of these runs it.
PROGRAMS = frozenset({".exe", ".msi", ".msix", ".appx", ".lnk", ".url", ".appref-ms"})
#: These run too, but somebody who asks for one wants to see it.
SCRIPTS = frozenset(
    ".bat .cmd .ps1 .psm1 .vbs .vbe .js .jse .wsf .wsh .hta .reg .scr .com .pif .jar .py .pyw "
    ".cpl .msc .inf .sh".split()
)
_UNFINISHED = frozenset({".crdownload", ".part", ".tmp", ".ini", ".download"})
_SKIP = frozenset(
    "node_modules __pycache__ venv env site-packages appdata dist build target bin obj".split()
)
#: shortcut: a very large disk is not looked through to the end; ask the Windows
#: search index instead if files start going missing.
SEARCH_S = 3.0

_KINDS = {
    "pdf": {".pdf"}, "word": {".doc", ".docx"}, "excel": {".xls", ".xlsx", ".csv"},
    "spreadsheet": {".xls", ".xlsx", ".csv"}, "powerpoint": {".ppt", ".pptx"},
    "presentation": {".ppt", ".pptx"}, "ppt": {".ppt", ".pptx"}, "zip": {".zip", ".rar", ".7z"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".gif"},
    "photo": {".png", ".jpg", ".jpeg", ".webp"}, "picture": {".png", ".jpg", ".jpeg", ".webp"},
    "screenshot": {".png", ".jpg", ".jpeg"}, "video": {".mp4", ".mkv", ".mov", ".avi", ".webm"},
    "notebook": {".ipynb"}, "installer": {".exe", ".msi", ".msix"},
    "setup": {".exe", ".msi", ".msix"}, "application": {".exe", ".msi", ".msix", ".lnk"},
    "app": {".exe", ".msi", ".msix", ".lnk"}, "program": {".exe", ".msi", ".msix", ".lnk"},
}
_FILLER = frozenset("the my a an file files document called named that this please".split())
_PLACE = "|".join(f.lower() for f in FOLDERS)
_IN = re.compile(
    rf"\s*\b(?:(?:from|in|on|inside|of) (?:the |my )?(?P<a>{_PLACE}|download)(?: folder)?"
    r"|(?:that |which )?i (?:have |had |just |recently )*(?P<b>download)ed)$", re.I,
)
_NEWEST = re.compile(r"\b(?:last|latest|newest|most recent|recent)(?:ly)?\b", re.I)


#: The folder last put on the screen, which is where "go into Semester 7" starts from.
#: shortcut: not updated when the person clicks elsewhere themselves; ask the window then.
shown: Path | None = None

_NUMBERS = {
    word: str(n)
    for n, words in enumerate(
        "one i,two ii,three iii,four iv,five v,six vi,seven vii,eight viii,nine ix,ten x".split(","), 1
    )
    for word in words.split()
}


@dataclass(frozen=True)
class Wanted:
    """What somebody said about a file, taken apart."""

    words: tuple[str, ...]
    endings: frozenset[str] = frozenset()
    place: str = ""
    folder: bool = False
    newest: bool = False

    @property
    def plainly_a_file(self) -> bool:
        return bool(self.endings or self.place or self.folder or self.newest)


def _words(text: str) -> list[str]:
    split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return re.findall(r"[^\W_]+", split.casefold())


def _same(word: str) -> str:
    """One spelling for what sounds alike: "VII" and "7", "optimisation" and "optimization"."""
    word = _NUMBERS.get(word, word)
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return re.sub(r"is(?=(?:e|ed|ing|ation)$)", "iz", word)


def understand(said: str) -> Wanted:
    place = ""
    if m := _IN.search(said):
        place = "Downloads" if m["b"] or m["a"].lower() == "download" else m["a"].title()
        place = "OneDrive" if place == "Onedrive" else place
        said = said[: m.start()]
    newest = bool(_NEWEST.search(said)) and bool(place or "download" in said.lower())
    if newest:
        said = re.sub(r"\bdownload(?:ed|s)?\b", "", _NEWEST.sub("", said), flags=re.I)
        place = place or "Downloads"
    endings: set[str] = set()
    if m := re.search(r"\.([A-Za-z][A-Za-z0-9]{0,5})$", said.strip()):
        endings = {"." + m[1].lower()}
        said = said.strip()[: m.start()]
    words = _words(said)
    folder = bool({"folder", "directory"} & set(words))
    kept = []
    for word in words:
        if word in _KINDS and not endings:
            endings = set(_KINDS[word])
        elif word not in _FILLER and word not in ("folder", "directory"):
            kept.append(word)
    return Wanted(tuple(kept), frozenset(endings), place, folder, newest)


def at(raw: str, home: Path) -> Path | None:
    """`raw` as a place: "C:/…", "~/…" or "Desktop/a.txt". None if it names no folder."""
    path = Path(raw.strip().strip('"').replace("\\", "/")).expanduser()
    if path.is_absolute():
        return path
    named = {f.lower(): f for f in FOLDERS}
    if path.parts and path.parts[0].lower() in named:
        return home / named[path.parts[0].lower()] / Path(*path.parts[1:])
    return None


def _walk(roots: list[Path]) -> Iterator[os.DirEntry[str]]:
    """Everything below `roots`, nearest the top first, until time runs out."""
    ends = time.monotonic() + SEARCH_S
    waiting = deque(roots)
    while waiting and time.monotonic() < ends:
        try:
            with os.scandir(waiting.popleft()) as entries:
                for entry in entries:
                    if entry.name[0] in ".~$":
                        continue
                    yield entry
                    if entry.is_dir(follow_symlinks=False) and entry.name.lower() not in _SKIP:
                        waiting.append(Path(entry.path))
        except OSError:
            continue


def near(wanted: Wanted) -> Path | None:
    """What somebody means, directly inside the folder on the screen."""
    if shown is None or not wanted.words or wanted.place:
        return None
    try:
        with os.scandir(shown) as entries:
            here = [e for e in entries if e.name[0] not in ".~$"]
    except OSError:
        return None
    if found := _best(wanted, here, shown):
        return found
    # A misspelt folder, if only one is close: "Optimaization Methods".
    close = [
        e.path for e in here
        if e.is_dir() and all(_sounds_like(w, _words(e.name)) for w in wanted.words)
    ]
    return Path(close[0]) if len(close) == 1 else None


def _sounds_like(word: str, names: list[str]) -> bool:
    word, names = _same(word), [_same(n) for n in names]
    return word in names or len(word) > 4 and bool(get_close_matches(word, names, 1, 0.85))


def find(wanted: Wanted, home: Path | None = None) -> Path | None:
    """The file or folder somebody means, the newest when several fit."""
    if not wanted.words and not wanted.newest:
        return None
    home = home or Path.home()
    roots = [home / f for f in ([wanted.place] if wanted.place else FOLDERS)]
    return near(wanted) or _best(wanted, _walk(roots), home / wanted.place)


def _best(wanted: Wanted, entries: Iterable[os.DirEntry[str]], top: Path) -> Path | None:
    words = [_same(w) for w in wanted.words]
    spoken = set(words)
    squashed = "".join(words)
    best: tuple[tuple[bool, bool, float], str] | None = None
    for entry in entries:
        is_dir = entry.is_dir(follow_symlinks=False)
        stem, ending = (entry.name, "") if is_dir else os.path.splitext(entry.name)
        ending = ending.lower()
        if wanted.folder and not is_dir or (wanted.endings and ending not in wanted.endings):
            continue
        # Nobody runs a program by accident: it has to be asked for as one, or by its place.
        if ending in _UNFINISHED or (ending in PROGRAMS and not (wanted.endings or wanted.place)):
            continue
        if wanted.newest and (is_dir or Path(entry.path).parent != top):
            continue
        have = [_same(w) for w in _words(stem)]
        joined = "".join(have)
        if not (spoken <= set(have) or (len(squashed) > 3 and squashed in joined)):
            continue
        try:
            rank = (not is_dir, joined == squashed, entry.stat().st_mtime)
        except OSError:
            continue
        if best is None or rank > best[0]:
            best = (rank, entry.path)
    return Path(best[1]) if best else None


def inside(path: Path, most: int = 60) -> str:
    """The names in a folder, for a model to go on from. "" for anything else."""
    if not path.is_dir():
        return ""
    try:
        names = sorted(
            e.name + ("/" if e.is_dir() else "") for e in path.iterdir() if e.name[0] not in ".~$"
        )
    except OSError:
        return ""
    more = f", and {len(names) - most} more" if len(names) > most else ""
    return f"\nThis is {path}. Inside: {', '.join(names[:most]) or 'nothing'}{more}."


def _browse(path: Path) -> bool:
    """Go to a folder in the folder window that is already open, if there is one."""
    from core.reach import screen

    try:
        open_now = {str(w.handle): w for w in screen.windows() if w.program == "explorer"}
        if not open_now:
            return False
        went = subprocess.run(
            ["cscript", "//nologo", str(Path(__file__).with_name("folder_window.js")), str(path),
             *(f"{n}|{w.title}" for n, w in open_now.items())],
            capture_output=True, timeout=8, creationflags=0x08000000,  # no console window
        ).stdout.decode("ascii", "replace").strip()
        if went not in open_now:
            return False
        screen.bring_forward(open_now[went])
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def show(path: Path) -> OpenResult:
    """Open the folder it is in, with it picked out."""
    subprocess.Popen(f'explorer.exe /select,"{path}"')
    return OpenResult(True, f"Here is {path.name} in its folder")


def open_file(path: Path, *, run: bool = True) -> OpenResult:
    """Open it the way a double click would. A program starts only if `run`."""
    if sys.platform != "win32":
        return OpenResult(False, "I can only do that on Windows")
    if not path.exists():
        return OpenResult(False, f"{path.name} is not there any more")
    ending = path.suffix.lower() if path.is_file() else ""
    if ending in SCRIPTS:
        return open_in_editor(path) if editor_command() else show(path)
    if ending in PROGRAMS and not run:
        return show(path)
    if path.is_dir():
        global shown
        shown = path = path.resolve()
        if _browse(path):
            return OpenResult(True, f"Opening {path.name}")
    os.startfile(str(path), cwd=str(path.parent))
    return OpenResult(True, f"Opening {path.name}")
