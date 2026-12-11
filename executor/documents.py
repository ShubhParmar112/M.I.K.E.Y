"""Text in and out of the files people actually have: Word, PDF, scans, web pages."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import zipfile
from html import escape
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from typing import Any

#: What PyMuPDF can read besides plain text. In a picture, the words are recognised.
READABLE = frozenset(
    {".pdf", ".docx", ".xlsx", ".pptx", ".epub", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
)
#: shortcut: a longer scan is read this far, or one answer would take minutes.
SCANNED_PAGES = 60
#: Formats that are not text inside, and that nothing here can write.
BINARY = frozenset(
    ".pdf .doc .xls .xlsx .ppt .pptx .epub .zip .rar .7z .png .jpg .jpeg .gif .webp .ico .mp3 .mp4 "
    ".mkv .mov .avi .wav .exe .dll .msi .lnk .db .sqlite".split()
)

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.document.main+xml"/></Types>'
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/></Relationships>'
)


def read_document(path: Path) -> str:
    import fitz

    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise ValueError(f"{path.name} is locked with a password, so I can't read it")
        pages = [page.get_text().strip() for page in doc]
        # A page of a few stray letters is a picture too: a stamp, or only its number.
        bare = [i for i, text in enumerate(pages) if len(text) < 30 and doc[i].get_images()]
        if path.suffix.lower() not in (".docx", ".xlsx", ".pptx", ".epub"):
            for i, text in zip(bare, _recognise(doc, bare[:SCANNED_PAGES]), strict=False):
                pages[i] = text or pages[i]
            if len(bare) > SCANNED_PAGES:
                pages.append(f"[Only the first {SCANNED_PAGES} scanned pages were read, of {len(bare)}]")
    return "\n\n".join(pages).strip()


def notebook(text: str) -> str:
    """What was written in a Jupyter notebook, without the pictures stored inside it."""
    cells = json.loads(text).get("cells", [])
    return "\n\n".join("".join(cell.get("source", [])) for cell in cells).strip()


# Windows' own text recognition, on this computer.
_RECOGNISE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$wait=([System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and
  $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function Wait-For($op,$kind){$t=$wait.MakeGenericMethod($kind).Invoke($null,@($op));$t.Wait();$t.Result}
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
foreach($f in Get-ChildItem $env:MIKEY_SCANS -Filter *.png|Sort-Object Name){
  $file=Wait-For ([Windows.Storage.StorageFile]::GetFileFromPathAsync($f.FullName)) ([Windows.Storage.StorageFile])
  $stream=Wait-For ($file.OpenAsync(0)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder=Wait-For ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap=Wait-For ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $result=Wait-For ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  [Console]::Write((($result.Lines|ForEach-Object{$_.Text}) -join "`n")+[char]12)
  $stream.Dispose()
}
"""


def _recognise(doc: Any, pages: list[int]) -> list[str]:
    """The words in pictures of pages. shortcut: Windows only, in the languages Windows is
    set up for."""
    if not pages or sys.platform != "win32":
        return []
    import fitz

    from core.reach.computer import _powershell

    with tempfile.TemporaryDirectory() as folder:
        for n, page in enumerate(pages):
            # Enough for small print, within the size the recogniser takes.
            scale = 2400 / max(doc[page].rect.width, doc[page].rect.height, 1)
            doc[page].get_pixmap(matrix=fitz.Matrix(scale, scale)).save(f"{folder}/{n:04}.png")
        return [t.strip() for t in _powershell(_RECOGNISE, {"MIKEY_SCANS": folder}, 100).split("\f")[:-1]]


def _paragraphs(text: str) -> str:
    # Control characters are not allowed in XML, and Word refuses the whole file over one.
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>'
        for line in clean.split("\n")
    )


def word(text: str, add_to: bytes | None = None) -> bytes:
    """A Word document with a paragraph per line. shortcut: plain paragraphs, no headings
    or bold; use python-docx when formatting is asked for. `add_to` keeps all of its own."""
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        if add_to is None:
            new.writestr("[Content_Types].xml", _TYPES)
            new.writestr("_rels/.rels", _RELS)
            new.writestr("word/_rels/document.xml.rels", re.sub(r"<Relationship .*?/>", "", _RELS))
            new.writestr(
                "word/document.xml",
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{_W}">'
                f"<w:body>{_paragraphs(text)}</w:body></w:document>",
            )
        else:
            with zipfile.ZipFile(BytesIO(add_to)) as old:
                for item in old.infolist():
                    data = old.read(item)
                    if item.filename == "word/document.xml":
                        xml = data.decode("utf-8")
                        # The last section's settings have to stay the last thing in the body.
                        end = xml.rindex("</w:body>")
                        section = xml.rfind("<w:sectPr", 0, end)
                        if section > xml.rfind("</w:p>", 0, end):
                            end = section
                        data = (xml[:end] + _paragraphs(text) + xml[end:]).encode("utf-8")
                    new.writestr(item, data)
    return out.getvalue()


class _Page(HTMLParser):
    _HIDDEN = frozenset({"script", "style", "noscript", "template", "svg", "head", "nav", "footer"})
    _BLOCKS = frozenset(
        "p div br li tr h1 h2 h3 h4 h5 h6 section article header table ul ol dt dd blockquote pre".split()
    )

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.title = ""
        self._hidden: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title" and not self.title:
            self._in_title = True
        elif tag == "body":
            self._hidden.clear()  # a <head> nobody closed
        elif tag in self._HIDDEN:
            self._hidden.append(tag)
        elif tag in self._BLOCKS:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in self._hidden:
            while self._hidden.pop() != tag:
                pass
        elif tag in self._BLOCKS:
            self.text.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._hidden:
            self.text.append(data)


def page_text(html: str) -> str:
    """What a person would read on the page, without the code around it."""
    page = _Page()
    page.feed(html)
    lines = (" ".join(line.split()) for line in "".join(page.text).split("\n"))
    body = "\n".join(line for line in lines if line)
    title = " ".join(page.title.split())
    return f"{title}\n\n{body}".strip() if title else body
