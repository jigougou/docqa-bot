"""将支持的文档解析为纯文本，不执行文档中的内容。"""

from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}


def extract_text(path: str | Path) -> str:
    path = Path(path)
    extension = path.suffix.lower()
    if extension in {".txt", ".md"}:
        raw = path.read_bytes()
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return raw.decode("gbk")
    if extension == ".pdf":
        return "\n\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    if extension == ".docx":
        document = Document(path)
        parts = []
        for element in document.element.body:
            if element.tag == qn("w:p"):
                parts.append(Paragraph(element, document).text)
            elif element.tag == qn("w:tbl"):
                table = Table(element, document)
                parts.extend("\t".join(cell.text for cell in row.cells) for row in table.rows)
        return "\n".join(parts)
    raise ValueError("仅支持 .txt、.md、.pdf、.docx 文档")
