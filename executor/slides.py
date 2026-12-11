"""PowerPoint files, written from a plain outline.

    # The title of the deck          the first one is the title slide
    A line under it
    # A slide
    - a point
      - a detail
    # Two things side by side        each `##` is a column, three at most
    ## Left
    - a point
    ## Right
    - a point
    # A slide with only a title      a section break

Titles and text are real placeholders, so a theme, the outline view and the Designer all
work on them. shortcut: no pictures, tables, charts or speaker notes; use python-pptx when
those are asked for.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from html import escape
from io import BytesIO
from zlib import crc32

_NS = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
)
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_TYPE = "application/vnd.openxmlformats-officedocument.presentationml"
_PT = 12_700
WIDTH, HEIGHT = 960, 540  # points: 16 by 9
EDGE = 56
#: Dark, accent. One is picked by the title, so two decks do not look the same.
PALETTES = [
    ("14213D", "C8590A"), ("12312B", "0F766E"), ("2B1B3D", "8B3FA8"),
    ("1C2430", "1D5FBF"), ("3A1620", "B3263F"),
]
INK = "1F2328"
#: Largest first. Below the last a room cannot read it.
SIZES = (30, 28, 26, 24, 22, 20, 18, 16)


class TooFull(ValueError):
    """A slide holds more than anybody could read on it."""


@dataclass
class _Slide:
    title: str
    columns: list[tuple[str, list[str]]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not any(heading or lines for heading, lines in self.columns)


def _outline(text: str) -> list[_Slide]:
    found: list[_Slide] = []
    for raw in text.replace("\r", "").split("\n"):
        line = re.sub(r"\*\*|__|`", "", raw.rstrip())
        line = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", line)
        if m := re.match(r"#\s+(.+)", line):
            found.append(_Slide(m[1]))
        elif found and line.strip() and line.strip() != "---":
            columns = found[-1].columns
            if m := re.match(r"#{2,}\s+(.+)", line):
                columns.append((m[1], []))
            else:
                if not columns:
                    columns.append(("", []))
                columns[-1][1].append(line)
    if not found:
        raise ValueError("a presentation needs an outline: '# Title' starts each slide, '- ' each point")
    for n, slide in enumerate(found, 1):
        if len(slide.columns) > 3:
            raise TooFull(f"slide {n}, '{slide.title}', has more than three columns. Split it")
    return found


def _rows(text: str, size: float, width: float) -> int:
    return -(-len(text) // max(1, int(width / (size * 0.52))))


def _fit(slide: _Slide, number: int, width: float, height: float) -> int:
    """The largest size at which every column fits."""
    for size in SIZES:
        tallest = max(
            (_rows(head, size, width) * size * 1.2 + 10 if head else 0)
            + sum(_rows(line.strip(), size, width - 24) * size * 1.2 + size * 0.45 for line in lines)
            for head, lines in slide.columns
        )
        if tallest <= height:
            return size
    raise TooFull(f"slide {number}, '{slide.title}', has too much text on it. Shorten it or split it in two")


def _run(text: str, size: int, color: str, bold: bool = False) -> str:
    return (
        f'<a:r><a:rPr lang="en-GB" sz="{size * 100}" b="{int(bold)}"><a:solidFill><a:schemeClr val="{color}"/>'
        f"</a:solidFill></a:rPr><a:t>{escape(text)}</a:t></a:r>"
    )


def _points(heading: str, lines: list[str], size: int) -> str:
    out = ""
    if heading:
        out = f'<a:p><a:pPr marL="0" indent="0"><a:spcAft><a:spcPts val="1000"/></a:spcAft><a:buNone/></a:pPr>{_run(heading, size, "accent1", True)}</a:p>'
    for line in lines:
        m = re.match(r"(\s*)([-*•]|\d+[.)])\s+(.+)", line)
        deep = bool(m and len(m[1].expandtabs(4)) >= 2)
        mark = size - 2 if deep else size
        if m:
            hang = 34 if m[2][0].isdigit() else 24
            left = (hang + (28 if deep else 2)) * _PT
            mark_is = (
                '<a:buFont typeface="+mj-lt"/><a:buAutoNum type="arabicPeriod"/>' if m[2][0].isdigit()
                else f'<a:buFont typeface="Arial"/><a:buChar char="{"–" if deep else "•"}"/>'
            )
            how = (
                f'marL="{left}" indent="{-hang * _PT}"' + (' lvl="1"' if deep else ""),
                f'<a:buClr><a:schemeClr val="accent1"/></a:buClr>{mark_is}',
            )
        else:
            how = 'marL="0" indent="0"', "<a:buNone/>"
        out += (
            f'<a:p><a:pPr {how[0]}><a:spcAft><a:spcPts val="{int(size * 45)}"/></a:spcAft>{how[1]}</a:pPr>'
            f'{_run(m[3] if m else line.strip(), mark, "tx1")}</a:p>'
        )
    return out or "<a:p/>"


def _box(
    ident: int, name: str, kind: str, at: tuple[float, float, float, float], words: str, anchor: str = "t"
) -> str:
    """A placeholder (`kind` is its XML attributes), or a plain text box without one."""
    x, y, w, h = (int(v * _PT) for v in at)
    holder = f"<p:ph {kind}/>" if kind else ""
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{ident}" name="{name}"/><p:cNvSpPr/><p:nvPr>{holder}</p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="{anchor}"><a:normAutofit/></a:bodyPr><a:lstStyle/>{words}</p:txBody></p:sp>'
    )


def _bar(ident: int, at: tuple[float, float, float, float]) -> str:
    x, y, w, h = (int(v * _PT) for v in at)
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{ident}" name="Colour {ident}"/><p:cNvSpPr/><p:nvPr userDrawn="1"/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        '<a:solidFill><a:schemeClr val="accent1"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr></p:sp>'
    )


def _tree(shapes: str, fill: str = "") -> str:
    back = f'<p:bg><p:bgPr><a:solidFill><a:schemeClr val="{fill}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>' if fill else ""
    return (
        f'<p:cSld>{back}<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        f"{shapes}</p:spTree></p:cSld>"
    )


_OPENING = (EDGE, 150, WIDTH - 2 * EDGE - 80, 170)
_UNDER = (EDGE, 340, WIDTH - 2 * EDGE - 80, 90)
_TITLE = (EDGE, 40, WIDTH - 2 * EDGE, 76)
_BODY = (EDGE, 140, WIDTH - 2 * EDGE, 340)
_NUMBER = (WIDTH - EDGE - 60, 500, 60, 18)
_NUMBER_WORDS = '<a:p><a:pPr algn="r"/><a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum"><a:rPr lang="en-GB" sz="1100"><a:solidFill><a:schemeClr val="tx1"><a:lumMod val="60000"/><a:lumOff val="40000"/></a:schemeClr></a:solidFill></a:rPr><a:t>‹#›</a:t></a:fld></a:p>'


def _title_size(title: str, width: float, rows: int, sizes: tuple[int, ...]) -> int:
    return next((s for s in sizes if _rows(title, s, width) <= rows), sizes[-1])


def _draw(slide: _Slide, number: int) -> tuple[int, str]:
    """(which layout it uses, its shapes)."""
    if number == 1 or slide.empty:
        kind = 'type="ctrTitle"' if number == 1 else 'type="title"'
        size = _title_size(slide.title, _OPENING[2], 3, (48, 44, 40, 34))
        shapes = _box(2, "Title", kind, _OPENING, f"<a:p>{_run(slide.title, size, 'bg1', True)}</a:p>", "b")
        under = [re.sub(r"^\s*[-*•]\s+", "", line).strip() for _, lines in slide.columns for line in lines]
        if number == 1 and under:
            words = "".join(f'<a:p><a:pPr marL="0" indent="0"><a:buNone/></a:pPr>{_run(u, 20, "bg1")}</a:p>' for u in under[:3])
            shapes += _box(3, "Subtitle", 'type="subTitle" idx="1"', _UNDER, words)
        return (1 if number == 1 else 3), shapes
    size = _title_size(slide.title, _TITLE[2], 2, (34, 30, 26))
    shapes = _box(2, "Title", 'type="title"', _TITLE, f"<a:p>{_run(slide.title, size, 'tx2', True)}</a:p>", "b")
    count, gap = len(slide.columns), 36
    width = (_BODY[2] - gap * (count - 1)) / count
    size = _fit(slide, number, width, _BODY[3])
    for n, (heading, lines) in enumerate(slide.columns):
        at = (_BODY[0] + n * (width + gap), _BODY[1], width, _BODY[3])
        # The layout has one place for text; further columns are text boxes.
        shapes += _box(3 + n, f"Text {n + 1}", 'idx="1"' if n == 0 else "", at, _points(heading, lines, size))
    shapes += _box(9, "Slide number", 'type="sldNum" sz="quarter" idx="12"', _NUMBER, _NUMBER_WORDS)
    return 2, shapes


def _rels(items: list[tuple[str, str]]) -> str:
    inside = "".join(
        f'<Relationship Id="rId{n}" Type="{_REL}/{kind}" Target="{to}"/>' for n, (kind, to) in enumerate(items, 1)
    )
    return f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{inside}</Relationships>'


def _theme(dark: str, accent: str) -> str:
    def rgb(name: str, value: str) -> str:
        return f'<a:{name}><a:srgbClr val="{value}"/></a:{name}>'

    others = ["5B6B7F", "B08900", "3C7A57", "7A5195", "9A4D2E"]
    colors = rgb("dk1", INK) + rgb("lt1", "FFFFFF") + rgb("dk2", dark) + rgb("lt2", "F4F2EE") + "".join(
        rgb(f"accent{n}", c) for n, c in enumerate([accent, *others], 1)
    ) + rgb("hlink", accent) + rgb("folHlink", "5B6B7F")
    fonts = "".join(
        f'<a:{k}Font><a:latin typeface="{f}"/><a:ea typeface=""/><a:cs typeface=""/></a:{k}Font>'
        for k, f in (("major", "Segoe UI Semibold"), ("minor", "Segoe UI"))
    )
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    line = f'<a:ln w="9525">{fill}</a:ln>'
    effect = "<a:effectStyle><a:effectLst/></a:effectStyle>"
    return (
        f'{_HEAD}<a:theme {_NS.split(" ")[0]} name="Mikey"><a:themeElements><a:clrScheme name="Mikey">{colors}</a:clrScheme>'
        f'<a:fontScheme name="Mikey">{fonts}</a:fontScheme><a:fmtScheme name="Mikey"><a:fillStyleLst>{fill * 3}</a:fillStyleLst>'
        f"<a:lnStyleLst>{line * 3}</a:lnStyleLst><a:effectStyleLst>{effect * 3}</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst>"
        "</a:fmtScheme></a:themeElements></a:theme>"
    )


def slides(outline: str) -> bytes:
    """The .pptx for an outline. Raises ValueError with what to change if it cannot be one."""
    deck = _outline(outline)
    drawn = [_draw(slide, n) for n, slide in enumerate(deck, 1)]
    dark, accent = PALETTES[crc32(deck[0].title.encode()) % len(PALETTES)]
    title, body = (f'<a:p><a:r><a:rPr lang="en-GB"/><a:t>{t}</a:t></a:r></a:p>' for t in ("Title", "Text"))
    band = _bar(20, (0, 0, 14, HEIGHT))
    layouts = [
        ("title", "Opening", _tree(band + _box(2, "Title", 'type="ctrTitle"', _OPENING, title, "b") + _box(3, "Subtitle", 'type="subTitle" idx="1"', _UNDER, body), "tx2")),
        ("obj", "Title and text", _tree(_box(2, "Title", 'type="title"', _TITLE, title, "b") + _box(3, "Text", 'idx="1"', _BODY, body) + _box(9, "Slide number", 'type="sldNum" sz="quarter" idx="12"', _NUMBER, _NUMBER_WORDS))),
        ("secHead", "Section", _tree(band + _box(2, "Title", 'type="title"', _OPENING, title, "b"), "tx2")),
    ]
    parts = {"ppt/theme/theme1.xml": (_theme(dark, accent), "application/vnd.openxmlformats-officedocument.theme+xml")}
    for n, (kind, name, tree) in enumerate(layouts, 1):
        tree = tree.replace("<p:cSld>", f'<p:cSld name="{name}">')
        parts[f"ppt/slideLayouts/slideLayout{n}.xml"] = (
            f'{_HEAD}<p:sldLayout {_NS} type="{kind}" preserve="1">{tree}<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>', f"{_TYPE}.slideLayout+xml")
        parts[f"ppt/slideLayouts/_rels/slideLayout{n}.xml.rels"] = (_rels([("slideMaster", "../slideMasters/slideMaster1.xml")]), "")
    level = '<a:defRPr sz="{0}"><a:solidFill><a:schemeClr val="{1}"/></a:solidFill><a:latin typeface="+{2}-lt"/></a:defRPr>'
    styles = (
        f'<p:titleStyle><a:lvl1pPr algn="l">{level.format(3400, "tx2", "mj")}</a:lvl1pPr></p:titleStyle>'
        f'<p:bodyStyle><a:lvl1pPr marL="254000" indent="-228600"><a:buFont typeface="Arial"/><a:buChar char="•"/>{level.format(2400, "tx1", "mn")}</a:lvl1pPr>'
        f'<a:lvl2pPr marL="558800" indent="-228600"><a:buFont typeface="Arial"/><a:buChar char="–"/>{level.format(2000, "tx1", "mn")}</a:lvl2pPr></p:bodyStyle>'
        f'<p:otherStyle><a:lvl1pPr>{level.format(1800, "tx1", "mn")}</a:lvl1pPr></p:otherStyle>'
    )
    ids = "".join(f'<p:sldLayoutId id="{2147483649 + n}" r:id="rId{n}"/>' for n in range(1, 4))
    own = (
        _box(2, "Title", 'type="title"', _TITLE, title, "b")
        + _box(3, "Text", 'type="body" idx="1"', _BODY, body)
        + _box(9, "Slide number", 'type="sldNum" sz="quarter" idx="4"', _NUMBER, _NUMBER_WORDS)
    )
    parts["ppt/slideMasters/slideMaster1.xml"] = (
        f"{_HEAD}<p:sldMaster {_NS}>{_tree(own, 'bg1')}"
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        f"<p:sldLayoutIdLst>{ids}</p:sldLayoutIdLst><p:txStyles>{styles}</p:txStyles></p:sldMaster>", f"{_TYPE}.slideMaster+xml")
    parts["ppt/slideMasters/_rels/slideMaster1.xml.rels"] = (
        _rels([("slideLayout", f"../slideLayouts/slideLayout{n}.xml") for n in (1, 2, 3)] + [("theme", "../theme/theme1.xml")]), "")
    for n, (layout, shapes) in enumerate(drawn, 1):
        parts[f"ppt/slides/slide{n}.xml"] = (
            f"{_HEAD}<p:sld {_NS}>{_tree(shapes)}<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>", f"{_TYPE}.slide+xml")
        parts[f"ppt/slides/_rels/slide{n}.xml.rels"] = (_rels([("slideLayout", f"../slideLayouts/slideLayout{layout}.xml")]), "")
    ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n + 2}"/>' for n in range(1, len(deck) + 1))
    parts["ppt/presentation.xml"] = (
        f'{_HEAD}<p:presentation {_NS}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>{ids}</p:sldIdLst>'
        f'<p:sldSz cx="{WIDTH * _PT}" cy="{HEIGHT * _PT}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>', f"{_TYPE}.presentation.main+xml")
    parts["ppt/_rels/presentation.xml.rels"] = (
        _rels([("slideMaster", "slideMasters/slideMaster1.xml"), ("theme", "theme/theme1.xml")] + [("slide", f"slides/slide{n}.xml") for n in range(1, len(deck) + 1)]), "")
    parts["_rels/.rels"] = (_rels([("officeDocument", "ppt/presentation.xml")]), "")
    types = "".join(f'<Override PartName="/{name}" ContentType="{kind}"/>' for name, (_, kind) in parts.items() if kind)
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        new.writestr("[Content_Types].xml", f'{_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>{types}</Types>')
        for name, (xml, _) in parts.items():
            new.writestr(name, xml)
    return out.getvalue()
