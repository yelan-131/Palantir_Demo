"""Read request-owned attachments in sections small enough for a model tool result."""

import csv
import io
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf
from openpyxl import load_workbook

READ_CHARS = 8_000
PDF_PARSE_LOCK = Lock()
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class AttachmentReadError(ValueError):
    """The requested attachment section could not be returned."""


def _read_span(parts: Iterable[str], offset: int) -> str:
    """Return one extra character so the caller can tell whether more exists."""
    output = io.StringIO()
    for part in parts:
        if offset >= len(part):
            offset -= len(part)
            continue
        output.write(part[offset:offset + READ_CHARS + 1 - output.tell()])
        offset = 0
        if output.tell() > READ_CHARS:
            break
    return output.getvalue()


def _read_section(parts: Iterable[str], section: int, offset: int, total: int) -> dict:
    text = _read_span(parts, offset)
    if len(text) > READ_CHARS:
        next_section = {"section": section, "offset": offset + READ_CHARS}
    elif section < total:
        next_section = {"section": section + 1, "offset": 0}
    else:
        next_section = None
    return {"text": text[:READ_CHARS], "section": section, "sections": total, "next": next_section}


def _require_section(section: int, sections: int) -> None:
    if not 1 <= section <= sections:
        raise AttachmentReadError(f"附件共有 {sections} 节，指定的节不存在")


def _read_pdf(path: Path, section: int, offset: int) -> dict:
    with PDF_PARSE_LOCK, pymupdf.open(path, filetype="pdf") as document:
        if document.needs_pass:
            raise AttachmentReadError("PDF 有密码保护，请解锁后重新添加")
        _require_section(section, document.page_count)
        text = document[section - 1].get_text(sort=True)
        result = _read_section((text,), section, offset, document.page_count)
        if not text.strip():
            result["note"] = "此页没有可提取的文字"
        return result


def _excel_rows(sheet) -> Iterator[str]:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    for row in sheet.iter_rows(values_only=True):
        writer.writerow(row)
        yield output.getvalue()
        output.seek(0)
        output.truncate()


def _read_excel(path: Path, section: int, offset: int) -> dict:
    with path.open("rb") as source:
        workbook = load_workbook(source, read_only=True, data_only=True, keep_links=False)
        try:
            _require_section(section, len(workbook.worksheets))
            sheet = workbook.worksheets[section - 1]
            sheet.reset_dimensions()
            result = _read_section(_excel_rows(sheet), section, offset, len(workbook.worksheets))
            return {**result, "section_name": sheet.title}
        finally:
            workbook.close()


def _word_paragraphs(document: BinaryIO) -> Iterator[str]:
    paragraph_tag = WORD_NS + "p"
    stack: list[ElementTree.Element] = []
    paragraph_depth = 0
    for event, element in ElementTree.iterparse(document, events=("start", "end")):
        if event == "start":
            stack.append(element)
            paragraph_depth += element.tag == paragraph_tag
            continue
        stack.pop()
        if element.tag == paragraph_tag:
            paragraph_depth -= 1
            text = "".join(node.text or "" for node in element.iter(WORD_NS + "t"))
            if stack:
                stack[-1].remove(element)
            yield text + "\n"
        elif not paragraph_depth and stack:
            stack[-1].remove(element)


def _read_word(path: Path, section: int, offset: int) -> dict:
    _require_section(section, 1)
    with ZipFile(path) as archive, archive.open("word/document.xml") as document:
        return _read_section(_word_paragraphs(document), section, offset, 1)


def _read_text(path: Path, section: int, offset: int) -> dict:
    _require_section(section, 1)
    try:
        with path.open(encoding="utf-8-sig", newline="\n") as stream:
            stream.seek(offset)
            text = stream.read(READ_CHARS)
            next_offset = stream.tell()
            has_more = bool(stream.read(1))
    except UnicodeError as exc:
        raise AttachmentReadError("此附件无法作为 UTF-8 文本读取") from exc
    if "\x00" in text:
        raise AttachmentReadError("此附件包含二进制内容，无法作为文本读取")
    return {
        "text": text, "section": section, "sections": 1,
        "next": {"section": section, "offset": next_offset} if has_more else None,
    }


def read_attachment(path: Path, name: str, *, section: int = 1, offset: int = 0) -> dict:
    """Read an attachment by one-indexed section and the offset returned in ``next``."""
    if offset < 0:
        raise AttachmentReadError("附件读取位置不能为负数")
    suffix = PurePosixPath(name).suffix.lower()
    reader = {".pdf": _read_pdf, ".xlsx": _read_excel, ".docx": _read_word}.get(suffix, _read_text)
    try:
        return reader(path, section, offset)
    except AttachmentReadError:
        raise
    except Exception as exc:
        raise AttachmentReadError("附件内容无法读取，请核对文件格式和读取位置") from exc
