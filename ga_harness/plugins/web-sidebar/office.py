"""Read-only Office previews for web-sidebar, standard library only.

OOXML documents (.docx/.xlsx/.pptx and their macro/template variants) are unzipped and turned into a
small static HTML page: paragraphs, headings, simple run formatting, tables, sheets and slide text, with
embedded images inlined as data URIs. Layout fidelity is intentionally approximate.

Other formats (.doc/.xls/.ppt/.odt/.ods/.odp/.rtf) need LibreOffice: when ``soffice`` is available
they are converted to PDF in a per-user cache directory and shown with the browser's PDF viewer.
"""
import base64
import hashlib
import html
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

DOCX_EXT = {".docx", ".docm", ".dotx", ".dotm"}
XLSX_EXT = {".xlsx", ".xlsm", ".xltx", ".xltm"}
PPTX_EXT = {".pptx", ".pptm", ".ppsx", ".potx"}
OOXML_EXT = DOCX_EXT | XLSX_EXT | PPTX_EXT
CONVERT_EXT = {".doc", ".xls", ".ppt", ".pps", ".odt", ".ods", ".odp", ".rtf", ".wps", ".et", ".dps"}
OFFICE_EXT = OOXML_EXT | CONVERT_EXT

FILE_LIMIT = 64 << 20         # largest Office file previewed
PART_LIMIT = 32 << 20         # largest single XML part read from the archive
IMAGE_LIMIT = 4 << 20         # images above this are left out
IMAGES_TOTAL = 24 << 20
MAX_ROWS = 1000
MAX_COLS = 60
MAX_SHEETS = 20
MAX_SLIDES = 300
CONVERT_TIMEOUT = 90

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "v": "urn:schemas-microsoft-com:vml",
}
W, A, R, P, S = (f"{{{NS[k]}}}" for k in ("w", "a", "r", "p", "s"))
IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
              ".bmp": "image/bmp", ".webp": "image/webp", ".svg": "image/svg+xml", ".tif": "image/tiff",
              ".tiff": "image/tiff"}

CSS = """
:root{color-scheme:light dark}
body{margin:0;padding:16px 20px;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  color:#1f2328;background:#fff;word-wrap:break-word}
@media (prefers-color-scheme:dark){body{color:#e6edf3;background:#0d1117}
  table,td,th{border-color:#30363d!important}th,.sheet-tabs a{background:#161b22!important}
  .slide{background:#161b22!important;border-color:#30363d!important}}
p{margin:0 0 .6em}h1,h2,h3,h4,h5,h6{margin:1em 0 .5em;line-height:1.3}
img{max-width:100%;height:auto}
table{border-collapse:collapse;margin:.6em 0;font-size:13px}
td,th{border:1px solid #d0d7de;padding:3px 7px;vertical-align:top;white-space:pre-wrap}
th{background:#f6f8fa;font-weight:600;color:#57606a;text-align:center}
.sheet{margin-bottom:28px;overflow:auto}.sheet h2{font-size:15px}
.sheet-tabs{position:sticky;top:-16px;padding:6px 0;background:inherit;display:flex;gap:6px;flex-wrap:wrap}
.sheet-tabs a{padding:2px 10px;border-radius:6px;background:#f6f8fa;color:inherit;text-decoration:none;font-size:12px}
.num{text-align:right}
.slide{border:1px solid #d0d7de;border-radius:8px;padding:14px 18px;margin:0 0 16px;background:#fafbfc}
.slide-no{font-size:12px;opacity:.6;margin-bottom:6px}
.notes{margin-top:8px;padding-top:6px;border-top:1px dashed #d0d7de;font-size:12px;opacity:.8}
.note{font-size:12px;opacity:.65;margin:0 0 12px}
li{margin:.1em 0}
"""


class OfficeError(Exception):
    pass


def esc(text):
    return html.escape(text or "", quote=True)


class Package:
    """An OOXML zip with size-capped part reads and relationship lookup."""

    def __init__(self, path):
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as e:
            raise OfficeError(f"not a valid Office Open XML file: {e}") from None
        self.names = {info.filename: info for info in self.zip.infolist()}
        self.images_used = 0

    def close(self):
        self.zip.close()

    def raw(self, name, limit=PART_LIMIT):
        info = self.names.get(name)
        if info is None or info.file_size > limit:
            return None
        with self.zip.open(info) as fh:
            data = fh.read(limit + 1)
        return data if len(data) <= limit else None

    def xml(self, name):
        data = self.raw(name)
        if data is None:
            return None
        if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data[:4096]:
            raise OfficeError("refusing XML with a DTD")
        try:
            return ET.fromstring(data)
        except ET.ParseError:
            return None

    def rels(self, part):
        """Relationship id -> (target part name or external URL, is_external) for ``part``."""
        folder, base = posixpath.split(part)
        tree = self.xml(posixpath.join(folder, "_rels", base + ".rels"))
        out = {}
        if tree is None:
            return out
        for rel in tree.findall(f"{{{NS['pr']}}}Relationship"):
            target, rid = rel.get("Target", ""), rel.get("Id", "")
            if rel.get("TargetMode") == "External":
                out[rid] = (target, True)
            elif target.startswith("/"):
                out[rid] = (target.lstrip("/"), False)
            else:
                out[rid] = (posixpath.normpath(posixpath.join(folder, target)), False)
        return out

    def image(self, name):
        """``<img>`` for an embedded image part (data URI), or a placeholder when skipped."""
        mime = IMAGE_MIME.get(posixpath.splitext(name)[1].lower())
        info = self.names.get(name)
        if not mime or info is None:
            return ""
        if info.file_size > IMAGE_LIMIT or self.images_used + info.file_size > IMAGES_TOTAL:
            return f'<p class="note">[image omitted: {esc(posixpath.basename(name))}]</p>'
        data = self.raw(name, IMAGE_LIMIT)
        if data is None:
            return ""
        self.images_used += len(data)
        return f'<img alt="" src="data:{mime};base64,{base64.b64encode(data).decode("ascii")}">'


# ---------------------------------------------------------------- Word
def _wval(el, tag):
    child = el.find(tag) if el is not None else None
    if child is None:
        return None
    return child.get(f"{W}val", "true")


def _on(value):
    return value is not None and value not in ("0", "false", "off", "none")


def _docx_run(pkg, rels, run):
    props = run.find(f"{W}rPr")
    parts = []
    for child in run:
        tag = child.tag
        if tag == f"{W}t":
            parts.append(esc(child.text))
        elif tag == f"{W}tab":
            parts.append("&emsp;")
        elif tag in (f"{W}br", f"{W}cr"):
            parts.append("<br>")
        elif tag in (f"{W}drawing", f"{W}pict", f"{W}object"):
            for blip in child.iter(f"{A}blip"):
                ref = rels.get(blip.get(f"{R}embed", ""))
                if ref and not ref[1]:
                    parts.append(pkg.image(ref[0]))
            for img in child.iter(f"{{{NS['v']}}}imagedata"):
                ref = rels.get(img.get(f"{R}id", ""))
                if ref and not ref[1]:
                    parts.append(pkg.image(ref[0]))
    text = "".join(parts)
    if not text or props is None:
        return text
    if _on(_wval(props, f"{W}b")):
        text = f"<b>{text}</b>"
    if _on(_wval(props, f"{W}i")):
        text = f"<i>{text}</i>"
    if _on(_wval(props, f"{W}u")):
        text = f"<u>{text}</u>"
    if _on(_wval(props, f"{W}strike")):
        text = f"<s>{text}</s>"
    valign = _wval(props, f"{W}vertAlign")
    if valign == "superscript":
        text = f"<sup>{text}</sup>"
    elif valign == "subscript":
        text = f"<sub>{text}</sub>"
    color = _wval(props, f"{W}color")
    if color and re.fullmatch(r"[0-9A-Fa-f]{6}", color) and color.upper() not in ("000000", "FFFFFF"):
        text = f'<span style="color:#{color}">{text}</span>'
    return text


def _docx_inline(pkg, rels, el):
    out = []
    for child in el:
        tag = child.tag
        if tag == f"{W}r":
            out.append(_docx_run(pkg, rels, child))
        elif tag == f"{W}hyperlink":
            inner = _docx_inline(pkg, rels, child)
            ref = rels.get(child.get(f"{R}id", ""))
            if ref and ref[1] and re.match(r"(?i)(https?|mailto):", ref[0]):
                out.append(f'<a href="{esc(ref[0])}" target="_blank" rel="noopener">{inner}</a>')
            else:
                out.append(inner)
        elif tag in (f"{W}ins", f"{W}smartTag", f"{W}sdt", f"{W}sdtContent", f"{W}fldSimple"):
            out.append(_docx_inline(pkg, rels, child))
    return "".join(out)


def _docx_paragraph(pkg, rels, para, styles):
    props = para.find(f"{W}pPr")
    style = _wval(props, f"{W}pStyle") or ""
    inner = _docx_inline(pkg, rels, para)
    name = styles.get(style, style).lower().replace(" ", "")
    level = None
    if name == "title":
        level = 1
    elif name == "subtitle":
        level = 2
    else:
        m = re.fullmatch(r"(?:heading|\u6807\u9898)(\d)", name)
        if m:
            level = min(max(int(m.group(1)), 1), 6)
    if level is None and props is not None:
        outline = _wval(props, f"{W}outlineLvl")
        if outline and outline.isdigit() and int(outline) < 6:
            level = int(outline) + 1
    align = _wval(props, f"{W}jc")
    attr = f' style="text-align:{"justify" if align == "both" else align}"' \
        if align in ("center", "right", "both") else ""
    if level:
        return f"<h{level}{attr}>{inner}</h{level}>", None
    numbered = props is not None and props.find(f"{W}numPr") is not None
    if numbered or name.startswith("listparagraph") or name.startswith("listbullet"):
        ilvl = props.find(f"{W}numPr/{W}ilvl") if props is not None else None
        depth = int(ilvl.get(f"{W}val", "0")) if ilvl is not None and ilvl.get(f"{W}val", "0").isdigit() else 0
        return inner, depth
    return f"<p{attr}>{inner or '&nbsp;'}</p>", None


def _docx_table(pkg, rels, table, styles):
    rows = []
    for tr in table.findall(f"{W}tr"):
        cells = []
        for tc in tr.findall(f"{W}tc"):
            props = tc.find(f"{W}tcPr")
            span = _wval(props, f"{W}gridSpan")
            merge = props.find(f"{W}vMerge") if props is not None else None
            if merge is not None and merge.get(f"{W}val") != "restart":
                cells.append('<td style="border-top:none"></td>')
                continue
            attr = f' colspan="{int(span)}"' if span and span.isdigit() and int(span) > 1 else ""
            cells.append(f"<td{attr}>{_docx_blocks(pkg, rels, tc, styles)}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return "<table>" + "".join(rows) + "</table>"


def _docx_blocks(pkg, rels, body, styles):
    out, items = [], []

    def flush():
        if items:
            out.append("<ul>" + "".join(f'<li style="margin-left:{d * 1.5}em">{t}</li>' for t, d in items) + "</ul>")
            items.clear()
    for child in body:
        if child.tag == f"{W}p":
            block, depth = _docx_paragraph(pkg, rels, child, styles)
            if depth is not None:
                items.append((block, depth))
                continue
            flush()
            out.append(block)
        elif child.tag == f"{W}tbl":
            flush()
            out.append(_docx_table(pkg, rels, child, styles))
        elif child.tag in (f"{W}sdt", f"{W}sdtContent", f"{W}customXml"):
            flush()
            out.append(_docx_blocks(pkg, rels, child, styles))
    flush()
    return "".join(out)


def render_docx(pkg):
    main = "word/document.xml"
    doc = pkg.xml(main)
    if doc is None:
        raise OfficeError("word/document.xml is missing")
    styles = {}
    tree = pkg.xml("word/styles.xml")
    if tree is not None:
        for st in tree.findall(f"{W}style"):
            name = st.find(f"{W}name")
            if name is not None:
                styles[st.get(f"{W}styleId", "")] = name.get(f"{W}val", "")
    body = doc.find(f"{W}body")
    return _docx_blocks(pkg, pkg.rels(main), body if body is not None else doc, styles)


# ---------------------------------------------------------------- Excel
def _col_index(ref):
    m = re.match(r"([A-Z]+)", ref or "")
    if not m:
        return None
    n = 0
    for ch in m.group(1):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _col_name(i):
    name = ""
    i += 1
    while i:
        i, rem = divmod(i - 1, 26)
        name = chr(65 + rem) + name
    return name


def _xlsx_text(el):
    return "".join(t.text or "" for t in el.iter(f"{S}t"))


def render_xlsx(pkg):
    book = pkg.xml("xl/workbook.xml")
    if book is None:
        raise OfficeError("xl/workbook.xml is missing")
    shared = []
    sst = pkg.xml("xl/sharedStrings.xml")
    if sst is not None:
        shared = [_xlsx_text(si) for si in sst.findall(f"{S}si")]
    rels = pkg.rels("xl/workbook.xml")
    sheets = []
    for sheet in book.iter(f"{S}sheet"):
        ref = rels.get(sheet.get(f"{R}id", ""))
        if ref and not ref[1]:
            sheets.append((sheet.get("name", ""), ref[0], sheet.get("state", "")))
    out, tabs = [], []
    for n, (name, part, state) in enumerate(sheets[:MAX_SHEETS]):
        tree = pkg.xml(part)
        if tree is None:
            continue
        grid, width, more = {}, 0, False
        for row in tree.iter(f"{S}row"):
            r = int(row.get("r", len(grid) + 1)) - 1 if str(row.get("r", "")).isdigit() else len(grid)
            if len(grid) >= MAX_ROWS:
                more = True
                break
            cells, col = {}, 0
            for c in row.findall(f"{S}c"):
                idx = _col_index(c.get("r"))
                col = col if idx is None else idx
                if col >= MAX_COLS:
                    more = True
                    break
                kind, v = c.get("t", "n"), c.find(f"{S}v")
                raw = v.text if v is not None and v.text is not None else ""
                if kind == "s":
                    value = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
                elif kind == "inlineStr":
                    inline = c.find(f"{S}is")
                    value = _xlsx_text(inline) if inline is not None else ""
                elif kind == "b":
                    value = "TRUE" if raw == "1" else "FALSE"
                else:
                    value = raw
                    if kind == "n" and re.fullmatch(r"-?\d+\.\d{10,}(E[-+]?\d+)?", raw):
                        try:
                            value = f"{float(raw):.10g}"
                        except ValueError:
                            pass
                if value != "":
                    cells[col] = (value, kind == "n" and raw != "")
                col += 1
            if cells:
                grid[r] = cells
                width = max(width, max(cells) + 1)
        anchor = f"sheet{n}"
        label = esc(name) + (" (hidden)" if state in ("hidden", "veryHidden") else "")
        tabs.append(f'<a href="#{anchor}">{label}</a>')
        if not grid:
            out.append(f'<div class="sheet" id="{anchor}"><h2>{label}</h2><p class="note">(empty)</p></div>')
            continue
        head = "<tr><th></th>" + "".join(f"<th>{_col_name(i)}</th>" for i in range(width)) + "</tr>"
        rows = []
        for r in sorted(grid):
            cells = grid[r]
            tds = "".join(
                (f'<td class="num">{esc(cells[i][0])}</td>' if cells[i][1] else f"<td>{esc(cells[i][0])}</td>")
                if i in cells else "<td></td>" for i in range(width))
            rows.append(f"<tr><th>{r + 1}</th>{tds}</tr>")
        note = f'<p class="note">Showing the first {MAX_ROWS} rows / {MAX_COLS} columns.</p>' if more else ""
        out.append(f'<div class="sheet" id="{anchor}"><h2>{label}</h2>{note}<table>{head}{"".join(rows)}</table></div>')
    if len(sheets) > MAX_SHEETS:
        out.append(f'<p class="note">{len(sheets) - MAX_SHEETS} more sheet(s) not shown.</p>')
    nav = f'<nav class="sheet-tabs">{"".join(tabs)}</nav>' if len(tabs) > 1 else ""
    return nav + "".join(out)


# ---------------------------------------------------------------- PowerPoint
def _ppt_paragraphs(body):
    out, items = [], []

    def flush():
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
            items.clear()
    for para in body.findall(f"{A}p"):
        runs = []
        for child in para:
            if child.tag in (f"{A}r", f"{A}fld"):
                text = esc("".join(t.text or "" for t in child.iter(f"{A}t")))
                props = child.find(f"{A}rPr")
                if props is not None and text:
                    if _on(props.get("b")):
                        text = f"<b>{text}</b>"
                    if _on(props.get("i")):
                        text = f"<i>{text}</i>"
                runs.append(text)
            elif child.tag == f"{A}br":
                runs.append("<br>")
        text = "".join(runs)
        if not text.strip():
            continue
        props = para.find(f"{A}pPr")
        bullet = props is not None and (props.find(f"{A}buChar") is not None or props.find(f"{A}buAutoNum") is not None)
        level = int(props.get("lvl", "0")) if props is not None and str(props.get("lvl", "0")).isdigit() else 0
        if bullet or level:
            items.append(f'<li style="margin-left:{level * 1.5}em">{text}</li>')
        else:
            flush()
            out.append(f"<p>{text}</p>")
    flush()
    return "".join(out)


def _ppt_shapes(pkg, rels, tree):
    out = []
    for el in tree:
        tag = el.tag
        if tag == f"{P}sp":
            ph = el.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
            body = el.find(f"{P}txBody")
            if body is None:
                continue
            content = _ppt_paragraphs(body)
            if content and ph is not None and ph.get("type") in ("title", "ctrTitle"):
                content = "<h2>" + re.sub(r"</?p>", "", content) + "</h2>"
            out.append(content)
        elif tag == f"{P}pic":
            blip = el.find(f".//{A}blip")
            ref = rels.get(blip.get(f"{R}embed", "")) if blip is not None else None
            if ref and not ref[1]:
                out.append(pkg.image(ref[0]))
        elif tag == f"{P}graphicFrame":
            for tbl in el.iter(f"{A}tbl"):
                rows = []
                for tr in tbl.findall(f"{A}tr"):
                    tds = "".join(f"<td>{_ppt_paragraphs(tc.find(f'{A}txBody')) if tc.find(f'{A}txBody') is not None else ''}</td>"
                                  for tc in tr.findall(f"{A}tc"))
                    rows.append(f"<tr>{tds}</tr>")
                out.append("<table>" + "".join(rows) + "</table>")
        elif tag == f"{P}grpSp":
            out.append(_ppt_shapes(pkg, rels, el))
    return "".join(out)


def render_pptx(pkg):
    pres = pkg.xml("ppt/presentation.xml")
    if pres is None:
        raise OfficeError("ppt/presentation.xml is missing")
    rels = pkg.rels("ppt/presentation.xml")
    parts = []
    for sld in pres.iter(f"{P}sldId"):
        ref = rels.get(sld.get(f"{R}id", ""))
        if ref and not ref[1]:
            parts.append(ref[0])
    out = []
    for n, part in enumerate(parts[:MAX_SLIDES], 1):
        tree = pkg.xml(part)
        if tree is None:
            continue
        slide_rels = pkg.rels(part)
        spt = tree.find(f"{P}cSld/{P}spTree")
        body = _ppt_shapes(pkg, slide_rels, spt) if spt is not None else ""
        notes = ""
        for target, external in slide_rels.values():
            if not external and "notesSlide" in target:
                ntree = pkg.xml(target)
                if ntree is None:
                    continue
                texts = []
                for sp in ntree.iter(f"{P}sp"):
                    ph = sp.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
                    tb = sp.find(f"{P}txBody")
                    if ph is not None and ph.get("type") == "body" and tb is not None:
                        texts.append(_ppt_paragraphs(tb))
                if any(texts):
                    notes = f'<div class="notes">{"".join(texts)}</div>'
        out.append(f'<section class="slide"><div class="slide-no">{n} / {len(parts)}</div>'
                   f'{body or "<p class=note>(no text)</p>"}{notes}</section>')
    if len(parts) > MAX_SLIDES:
        out.append(f'<p class="note">{len(parts) - MAX_SLIDES} more slide(s) not shown.</p>')
    return "".join(out)


# ---------------------------------------------------------------- entry points
def render(path):
    """Static HTML preview for an OOXML file at ``path``."""
    path = Path(path)
    ext = path.suffix.lower()
    if path.stat().st_size > FILE_LIMIT:
        raise OfficeError("file is too large to preview")
    pkg = Package(path)
    try:
        if ext in DOCX_EXT:
            body = render_docx(pkg)
        elif ext in XLSX_EXT:
            body = render_xlsx(pkg)
        elif ext in PPTX_EXT:
            body = render_pptx(pkg)
        else:
            raise OfficeError("unsupported format")
    finally:
        pkg.close()
    return ('<!doctype html><html><head><meta charset="utf-8"><base target="_blank">'
            f"<style>{CSS}</style></head><body>{body}</body></html>")


def soffice():
    """Path of a LibreOffice ``soffice`` executable, or None."""
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            exe = Path(base) / "LibreOffice" / "program" / "soffice.exe"
            if exe.is_file():
                return str(exe)
    mac = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    return str(mac) if mac.is_file() else None


def cache_dir():
    return Path(tempfile.gettempdir()) / "gah-office-preview"


def to_pdf(path):
    """Convert ``path`` to PDF with LibreOffice (cached by path, size and mtime); returns the PDF path."""
    exe = soffice()
    if not exe:
        raise OfficeError("LibreOffice (soffice) is required to preview this format")
    path = Path(path)
    st = path.stat()
    if st.st_size > FILE_LIMIT:
        raise OfficeError("file is too large to preview")
    key = hashlib.sha256(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")).hexdigest()[:24]
    out_dir = cache_dir() / key
    pdf = out_dir / (path.stem + ".pdf")
    if pdf.is_file():
        return pdf
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = (cache_dir() / "profile").resolve().as_uri()
    try:
        subprocess.run([exe, f"-env:UserInstallation={profile}", "--headless", "--norestore",
                        "--convert-to", "pdf", "--outdir", str(out_dir), str(path)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=CONVERT_TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise OfficeError("LibreOffice conversion timed out") from None
    except OSError as e:
        raise OfficeError(f"LibreOffice failed to start: {e}") from None
    if not pdf.is_file():
        raise OfficeError("LibreOffice could not convert this file")
    return pdf
