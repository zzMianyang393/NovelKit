"""批量导入（txt / md / docx 自动切章）与多格式导出（txt / epub / docx）。

全部基于 Python 标准库实现（零第三方依赖），保证在任何本地环境开箱即用。
"""
from __future__ import annotations

import html
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .config import path_of
from .db import DB
from .knowledge import save_chapter_text
from .pipeline import save_chapter_file
from .textutil import clean, word_count

# 匹配常见网文章节标题行：第1章 标题 / 第一百零三章：标题 / # 第12回 标题
RE_CH_HEAD = re.compile(
    r"^\s*(?:#{1,3}\s*)?第\s*([零〇一二两三四五六七八九十百千万\d]+)\s*[章回节卷]\s*[：:.\-—\s]*(.*)$"
)

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def parse_chapter_no(token: str) -> int | None:
    token = (token or "").strip()
    if token.isdigit():
        return int(token)
    if not token:
        return None
    total, section, num = 0, 0, 0
    for ch in token:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            if unit == 10000:
                section = (section + num) * unit
                total += section
                section, num = 0, 0
            else:
                if num == 0 and unit == 10 and section == 0:
                    num = 1
                section += num * unit
                num = 0
        else:
            return None
    res = total + section + num
    return res if res > 0 else None


def read_source_text(path: str | Path) -> str:
    """读取 .txt / .md / .docx 原文。"""
    p = Path(path)
    if not p.exists():
        raise ValueError(f"找不到文件：{p}")
    if p.suffix.lower() == ".docx":
        return _read_docx(p)
    raw_bytes = p.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _read_docx(path: Path) -> str:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(path) as z:
        if "word/document.xml" not in z.namelist():
            raise ValueError(f"不是有效的 docx 文件：{path}")
        root = ET.fromstring(z.read("word/document.xml"))
    paras: list[str] = []
    for p in root.findall(".//w:body/w:p", ns):
        texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
        line = "".join(texts).strip()
        if line:
            paras.append(line)
    return "\n\n".join(paras)


def split_chapters(raw_text: str, start_no: int = 1, renumber: bool = False) -> list[dict[str, Any]]:
    """把长文本按章节标题切成列表：[{"no", "title", "text", "words"}]。"""
    lines = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    found: list[tuple[int | None, str, list[str]]] = []
    cur_no: int | None = None
    cur_title = ""
    cur_buf: list[str] = []

    for ln in lines:
        m = RE_CH_HEAD.match(ln)
        if m and len(ln.strip()) <= 60:
            if cur_title or any(x.strip() for x in cur_buf):
                if cur_no is not None or found:
                    found.append((cur_no, cur_title, cur_buf))
            cur_no = parse_chapter_no(m.group(1))
            cur_title = m.group(2).strip()[:40]
            cur_buf = []
        else:
            cur_buf.append(ln)

    if cur_no is not None or (not found and any(x.strip() for x in cur_buf)):
        found.append((cur_no, cur_title, cur_buf))

    out: list[dict[str, Any]] = []
    seq = start_no
    used_nos: set[int] = set()
    for raw_no, title, buf in found:
        body = clean("\n".join(buf))
        if not body:
            continue
        if renumber or raw_no is None or raw_no in used_nos:
            no = seq
        else:
            no = raw_no
        used_nos.add(no)
        seq = no + 1
        out.append({
            "no": no,
            "title": title or f"第{no}章",
            "text": body,
            "words": word_count(body),
        })
    return out


def import_chapters(db: DB, pid: int, cfg: dict, slug: str,
                    chapters: list[dict[str, Any]], force: bool = False) -> dict[str, int]:
    """批量写入切好的章节到数据库和 chapters/<slug>/。"""
    stats = {"imported": 0, "overwritten": 0, "skipped": 0}
    for item in chapters:
        no = int(item["no"])
        title = str(item.get("title") or "")
        text = str(item.get("text") or "")
        if not text.strip():
            stats["skipped"] += 1
            continue
        existing = db.one("SELECT text FROM chapter WHERE project_id=? AND no=?", (pid, no))
        has_text = bool(existing and (existing["text"] or "").strip())
        if has_text and not force:
            stats["skipped"] += 1
            continue
        save_chapter_text(db, pid, no, text, title)
        save_chapter_file(cfg, no, title, text, slug)
        if has_text:
            stats["overwritten"] += 1
        else:
            stats["imported"] += 1
    return stats


# ---------------- 多格式导出 ----------------

def _chapters_of(db: DB, pid: int):
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    rows = db.q(
        "SELECT no, title, text FROM chapter WHERE project_id=? AND text<>'' ORDER BY no",
        (pid,),
    )
    if not rows:
        raise ValueError("当前项目没有已写正文可导出")
    return p, rows


def export_txt(db: DB, pid: int, cfg: dict, out_path: str = "") -> Path:
    p, rows = _chapters_of(db, pid)
    d = path_of(cfg, "exports")
    d.mkdir(parents=True, exist_ok=True)
    path = Path(out_path) if out_path else d / f"{p['slug']}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    parts = [f"《{p['title']}》", ""]
    if p["premise"]:
        parts += [p["premise"], ""]
    for r in rows:
        parts += [f"第{r['no']}章 {r['title'] or ''}".strip(), "", r["text"].strip(), "", ""]
    path.write_text("\n".join(parts).rstrip() + "\n", encoding="utf-8-sig")
    return path


def export_epub(db: DB, pid: int, cfg: dict, out_path: str = "") -> Path:
    """导出标准 EPUB 3（零外部依赖）。"""
    p, rows = _chapters_of(db, pid)
    d = path_of(cfg, "exports")
    d.mkdir(parents=True, exist_ok=True)
    path = Path(out_path) if out_path else d / f"{p['slug']}.epub"
    path.parent.mkdir(parents=True, exist_ok=True)

    book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_DNS, p['slug'])}"
    title_esc = html.escape(p["title"] or p["slug"])
    css = "body{font-family:serif;line-height:1.8;margin:1em;}h1{font-size:1.3em;margin:1em 0;}p{text-indent:2em;margin:0.5em 0;}"

    manifest_items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                      '<item id="css" href="style.css" media-type="text/css"/>']
    spine_items = []
    nav_links = []
    ch_files: list[tuple[str, str]] = []

    for r in rows:
        cid = f"ch{r['no']:04d}"
        fname = f"{cid}.xhtml"
        ctitle = f"第{r['no']}章 {r['title'] or ''}".strip()
        ctitle_esc = html.escape(ctitle)
        paras = [f"<p>{html.escape(ln.strip())}</p>" for ln in (r["text"] or "").splitlines() if ln.strip()]
        xhtml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">\n'
            f'<head><meta charset="utf-8"/><title>{ctitle_esc}</title><link rel="stylesheet" href="style.css"/></head>\n'
            f'<body><h1>{ctitle_esc}</h1>\n' + "\n".join(paras) + "\n</body></html>\n"
        )
        ch_files.append((fname, xhtml))
        manifest_items.append(f'<item id="{cid}" href="{fname}" media-type="application/xhtml+xml"/>')
        spine_items.append(f'<itemref idref="{cid}"/>')
        nav_links.append(f'<li><a href="{fname}">{ctitle_esc}</a></li>')

    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN">\n'
        f'<head><meta charset="utf-8"/><title>{title_esc} 目录</title></head>\n'
        f'<body><nav epub:type="toc" id="toc"><h1>{title_esc}</h1><ol>\n'
        + "\n".join(nav_links) + "\n</ol></nav></body></html>\n"
    )
    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">\n'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'  <dc:identifier id="uid">{book_id}</dc:identifier>\n'
        f'  <dc:title>{title_esc}</dc:title>\n'
        '  <dc:language>zh-CN</dc:language>\n'
        '</metadata>\n'
        '<manifest>\n  ' + "\n  ".join(manifest_items) + '\n</manifest>\n'
        '<spine>\n  ' + "\n  ".join(spine_items) + '\n</spine>\n'
        '</package>\n'
    )
    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>\n'
        '</container>\n'
    )

    with zipfile.ZipFile(path, "w") as z:
        # EPUB 规范要求 mimetype 为第一个条目且不压缩
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", css, compress_type=zipfile.ZIP_DEFLATED)
        for fname, xhtml in ch_files:
            z.writestr(f"OEBPS/{fname}", xhtml, compress_type=zipfile.ZIP_DEFLATED)
    return path


def _w_para(text: str, *, bold: bool = False, size: int = 24) -> str:
    esc = html.escape(text, quote=False)
    rpr = f"<w:rPr>{'<w:b/>' if bold else ''}<w:sz w:val=\"{size}\"/></w:rPr>"
    return f'<w:p><w:r>{rpr}<w:t xml:space="preserve">{esc}</w:t></w:r></w:p>'


def export_docx(db: DB, pid: int, cfg: dict, out_path: str = "") -> Path:
    """导出标准 OOXML .docx（零外部依赖，Word / WPS 均可直接打开）。"""
    p, rows = _chapters_of(db, pid)
    d = path_of(cfg, "exports")
    d.mkdir(parents=True, exist_ok=True)
    path = Path(out_path) if out_path else d / f"{p['slug']}.docx"
    path.parent.mkdir(parents=True, exist_ok=True)

    body_xml = [_w_para(p["title"] or p["slug"], bold=True, size=36)]
    if p["premise"]:
        body_xml.append(_w_para(p["premise"], size=22))
    for r in rows:
        ctitle = f"第{r['no']}章 {r['title'] or ''}".strip()
        body_xml.append(_w_para(ctitle, bold=True, size=28))
        for ln in (r["text"] or "").splitlines():
            if ln.strip():
                body_xml.append(_w_para("　　" + ln.strip(), size=24))

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>' + "".join(body_xml) + '<w:sectPr/></w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", doc_xml)
    return path
