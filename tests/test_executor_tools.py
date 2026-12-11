from __future__ import annotations

import sys
from pathlib import Path

import pytest

from core.executor_client import ExecutorClient
from executor.tools import Tools


def test_fs_write_read_list_roundtrip(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    assert tools.call("fs_write", {"path": "notes/a.txt", "content": "hello"}).ok
    r = tools.call("fs_read", {"path": "notes/a.txt"})
    assert r.ok and r.output == "hello"
    listing = tools.call("fs_list", {"path": "notes"})
    assert listing.ok and "f a.txt" in listing.output


def test_path_escape_is_blocked(tmp_path: Path) -> None:
    tools = Tools(tmp_path / "ws")
    for evil in ("..\\outside.txt", "../outside.txt", "C:\\Windows\\evil.txt"):
        r = tools.call("fs_write", {"path": evil, "content": "x"})
        assert not r.ok and "capability violation" in r.output
    r = tools.call("fs_read", {"path": "..\\..\\secrets.txt"})
    assert not r.ok and "capability violation" in r.output


def test_command_allowlist_enforced(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    r = tools.call("run_command", {"command": ["powershell", "-c", "whoami"]})
    assert not r.ok and "not in allowlist" in r.output
    r = tools.call("run_command", {"command": ["cmd.exe", "/c", "del"]})
    assert not r.ok and "not in allowlist" in r.output
    r = tools.call("run_command", {"command": ["python", "-c", "print('ok')"]})
    assert r.ok and "ok" in r.output


def test_drive_letter_paths_denied_everywhere(tmp_path: Path) -> None:
    """C:\\-style paths must be escape attempts on every OS — on Linux they are
    otherwise legal filenames, which is how this suite broke CI on ubuntu."""
    tools = Tools(tmp_path / "ws")
    r = tools.call("fs_read", {"path": "D:\\data\\secrets.txt"})
    assert not r.ok and "capability violation" in r.output


def test_command_timeout_kills_process_tree(tmp_path: Path, monkeypatch) -> None:
    import executor.tools as et

    monkeypatch.setattr(et, "COMMAND_TIMEOUT_S", 1)
    tools = Tools(tmp_path)
    r = tools.call("run_command", {"command": ["python", "-c", "import time; time.sleep(60)"]})
    assert not r.ok and "timed out" in r.output and "killed" in r.output


def test_run_command_children_are_marked_sandboxed(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    r = tools.call(
        "run_command",
        {"command": ["python", "-c", "import os; print(os.environ.get('MIKEY_SANDBOXED'))"]},
    )
    assert r.ok and r.output.strip() == "1"


def test_web_fetch_rejects_non_http(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    r = tools.call("web_fetch", {"url": "file:///C:/Windows/system.ini"})
    assert not r.ok and "capability violation" in r.output


def test_unknown_tool_rejected(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    r = tools.call("rm_rf", {})
    assert not r.ok and "unknown tool" in r.output


async def test_a_large_result_crosses_the_sandbox_boundary_intact(tmp_path: Path) -> None:
    """asyncio's default stream buffer is 64 KiB, so every reply above that used to
    fail with "Separator is not found" — and leave the rest of the line in the pipe
    for the next call to read as its own response. The executor deliberately allows
    a 1 MB read and a 100 KB fetch, so most of that range was unreachable.

    The second call is the real assertion: it proves the stream is still in step.
    """
    ws = tmp_path / "ws"
    ws.mkdir()
    big = "START\n" + ("payload line\n" * 30_000) + "END"
    assert len(big) > 64 * 1024
    (ws / "big.txt").write_text(big, encoding="utf-8")
    (ws / "small.txt").write_text("small", encoding="utf-8")

    client = ExecutorClient(ws)
    try:
        first = await client.call("fs_read", {"path": "big.txt"})
        second = await client.call("fs_read", {"path": "small.txt"})
    finally:
        await client.close()

    assert first.ok and first.output == big
    assert second.ok and second.output == "small", "the next response must not be a leftover"


async def test_text_survives_the_sandbox_boundary_in_both_directions(tmp_path: Path) -> None:
    """The stdio protocol is UTF-8; a child process on Windows assumes the system
    codepage unless told. Until it was told, every file M.I.K.E.Y wrote containing an
    em-dash, a curly quote or any non-Latin script was corrupted on the way in — and
    reading one back handed the model mojibake to reason about.
    """
    ws = tmp_path / "ws"
    ws.mkdir()
    text = "an em-dash — a curly ‘quote’ · देवनागरी · 日本語 · émoji 🚀"

    client = ExecutorClient(ws)
    try:
        wrote = await client.call("fs_write", {"path": "unicode.txt", "content": text})
        read_back = await client.call("fs_read", {"path": "unicode.txt"})
    finally:
        await client.close()

    assert wrote.ok
    assert (ws / "unicode.txt").read_text(encoding="utf-8") == text  # in
    assert read_back.ok and read_back.output == text  # and back out


def test_the_persons_own_files_are_in_reach_and_the_old_version_is_kept(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    tools = Tools(tmp_path / "ws", home)
    note = {"path": "Desktop/hello.docx", "content": "hello <world>"}
    assert tools.call("fs_write", note).ok
    assert (home / "Desktop" / "hello.docx").is_file()
    assert tools.call("fs_write", {**note, "content": "second & last", "append": True}).ok
    read = tools.call("fs_read", {"path": "Desktop/hello.docx"})
    assert read.ok and read.tainted
    assert read.output.split("\n") == ["hello <world>", "second & last"]
    # By name alone, as somebody would say it.
    assert tools.call("fs_read", {"path": "hello.docx"}).output == read.output
    said = tools.call("fs_write", {**note, "content": "new"}).output
    kept = sorted((tmp_path / "ws" / "replaced").iterdir())
    assert kept and "kept at" in said
    assert "hello <world>" in tools.call("fs_read", {"path": f"replaced/{kept[0].name}"}).output


def test_keys_system_folders_and_its_own_code_stay_out_of_reach(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / "Documents").mkdir()
    (home / "Documents" / ".env").write_text("KEY=1")
    tools = Tools(tmp_path / "ws", home)
    own = Path(__file__).resolve().parents[1]
    for path in (
        home / ".ssh" / "config", home / "Documents" / ".env", home / "server.pem",
        home / "AppData" / "Roaming" / "Startup" / "a.cmd", home / ".mikey" / "mikey.db",
        home / "Documents" / "WindowsPowerShell" / "profile.ps1", own / "core" / "policy" / "engine.py",
    ):
        for tool in ("fs_read", "fs_write"):
            r = tools.call(tool, {"path": str(path), "content": "x"})
            assert not r.ok and "off limits" in r.output, path


def test_a_page_is_read_as_text_and_the_home_network_is_not_the_web(tmp_path: Path) -> None:
    from executor.documents import page_text

    html = (
        "<html><head><title>News</title><style>b{}</style></head><body><nav>Menu</nav>"
        "<script>let a = '<p>no</p>'</script><h1>Rain &amp; wind</h1><p>Two <b>big</b> storms</p>"
    )
    assert page_text(html) == "News\n\nRain & wind\nTwo big storms"
    for url in ("http://127.0.0.1:43110/v1/health", "http://192.168.0.1/", "http://localhost/"):
        r = Tools(tmp_path).call("web_fetch", {"url": url})
        assert not r.ok and "not the web" in r.output


def test_a_long_file_comes_in_parts_that_add_up(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    text = "".join(f"line {n}\n" for n in range(2000))
    (tmp_path / "long.txt").write_text(text, encoding="utf-8", newline="")
    first = tools.call("fs_read", {"path": "long.txt", "size": 8000}).output
    count = int(first.split("part 1 of ")[1].split(".")[0])
    parts = [tools.call("fs_read", {"path": "long.txt", "size": 8000, "part": n}).output for n in range(1, count + 1)]
    assert "".join(p.split("]\n\n", 1)[1] for p in parts) == text
    assert "last part" in parts[-1]
    (tmp_path / "long.txt").write_text("changed", encoding="utf-8")
    assert tools.call("fs_read", {"path": "long.txt", "size": 8000}).output == "changed"


def test_a_scanned_pdf_is_read(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("uses Windows' own text recognition")
    import fitz

    page = fitz.open().new_page()
    page.insert_text((72, 100), "Invoice from Sharma Traders", fontsize=28)
    with fitz.open() as scan:
        scan.new_page().insert_image(page.rect, pixmap=page.get_pixmap(dpi=150))
        scan.save(tmp_path / "scan.pdf")
    assert "Sharma Traders" in Tools(tmp_path).call("fs_read", {"path": "scan.pdf"}).output


def test_a_presentation_is_made_from_an_outline(tmp_path: Path) -> None:
    tools = Tools(tmp_path)
    outline = "# Heat & cities\nA talk\n# Why <now>?\n- It is **hotter**\n  - by 2 C\n# A or B\n## A\n- x\n## B\n1. y"
    assert tools.call("fs_write", {"path": "a.pptx", "content": outline}).ok
    read = tools.call("fs_read", {"path": "a.pptx"}).output
    for words in ("Heat & cities", "Why <now>?", "It is hotter", "by 2 C", "y"):
        assert words in read
    full = "# T\n# Too much\n" + "- a long point that goes on and on and on\n" * 40
    refused = tools.call("fs_write", {"path": "a.pptx", "content": full})
    assert not refused.ok and "slide 2" in refused.output
    assert tools.call("fs_read", {"path": "a.pptx"}).output == read  # the good one is still there
    assert not tools.call("fs_write", {"path": "b.pptx", "content": "no outline"}).ok
