"""读知识库目录，把文件变成文档对象，顺手认出编号、标题、生效日期。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

RETIRED = {"废止", "已废止", "作废", "失效", "已失效"}
ARCHIVED = {"历史", "归档"}
SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt", ".html", ".htm"}

#: 文件名开头的编号就是 doc_id，与文件格式无关（契约 §0）。
_DOC_ID = re.compile(r"^(KB-\d+)")
_FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)
_STORE_CODE = re.compile(r"\bS\d{2}\b")

#: 正文里的生效日期：优先“自 2026 年 8 月 15 日起”“生效日期：2026-07-01”这类明确写法。
_CN_DATE = r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?"
_EFFECTIVE_PATTERNS = (
    re.compile(r"(?:自|从)\s*" + _CN_DATE + r"\s*(?:起|开始)"),
    re.compile(r"生效(?:日期)?[：: ]\s*" + _CN_DATE),
    re.compile(r"(?:执行|实施)(?:日期)?[：: ]\s*" + _CN_DATE),
)
_ANY_DATE = re.compile(_CN_DATE)
_EMAIL_DATE = re.compile(r"^Date:\s*(.+)$", re.M)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()

#: KB-001 §5.2：周报、会议纪要、活动复盘里的数字是人工估算，不能当答案。
ESTIMATE_TYPES = {"周报", "会议纪要", "复盘", "活动复盘"}


@dataclass
class Document:
    doc_id: str
    title: str
    text: str
    path: Path
    fmt: str
    doc_type: str = ""
    status: str = "现行"
    effective_from: Optional[date] = None
    superseded_by: Optional[str] = None
    stores: list[str] = field(default_factory=list)
    #: `stores` 是不是文档自己声明的。正文里认出来的门店只能当线索，
    #: 不能当硬过滤条件——KB-001 的正文里就举了 `s01` 当例子。
    stores_explicit: bool = False
    updated_at: Optional[date] = None
    warnings: list[str] = field(default_factory=list)

    @property
    def estimates_only(self) -> bool:
        return self.doc_type in ESTIMATE_TYPES

    @property
    def title_year(self) -> Optional[int]:
        match = re.search(r"(20\d{2})", self.title)
        return int(match.group(1)) if match else None

    def meta(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "title": self.title,
            "type": self.doc_type,
            "status": self.status,
            "effective_from": self.effective_from.isoformat() if self.effective_from else None,
            "superseded_by": self.superseded_by,
            "stores": self.stores,
            "stores_explicit": self.stores_explicit,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "estimates_only": self.estimates_only,
            "title_year": self.title_year,
            "format": self.fmt,
            "filename": self.path.name,
        }


class _VisibleText(HTMLParser):
    """只留可见正文，脚本、样式、导航这些标签里的内容不要。"""

    #: 这些标签的内容不是可见正文。`meta`、`link` 是空元素，没有结束标签，
    #: 所以不能用它们加减深度，否则计数永远回不到 0，正文会整篇丢掉。
    SKIP = {"script", "style", "head", "title", "nav", "footer"}
    BLOCK = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "header", "table", "ul", "ol", "article",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        # 保留单元格边界，让别名解析和问答复用 Markdown 的表头规则。
        self.row = None
        self.header = False
        self.tables = []
        self._skip_depth = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if not self._skip_depth:
            if tag == "table":
                # 嵌套表暂存父行，内层内容回填父单元格，不生成伪分隔行。
                self.tables.append((self.row, self.header))
                self.row = None
                self.header = False
            elif tag == "tr":
                self.row = []
                self.header = False
            elif tag in ("th", "td") and self.row is not None:
                self.header |= tag == "th"
                self.row.append([])
            elif tag in self.BLOCK and self.row:
                self.row[-1].append(" ")
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "tr" and self.row and not self._skip_depth:
            cells = [" ".join("".join(cell).split()).replace("|", "｜") for cell in self.row]
            parent = self.tables[-1][0] if self.tables else None
            if parent:
                parent[-1].append(" " + " ".join(cells) + " ")
            else:
                self.parts.extend(["\n", "| " + " | ".join(cells) + " |", "\n"])
                # 只有 th 明示列名。纯 td 首行仍须参与答案选择。
                if self.header:
                    self.parts.extend(["|" + "---|" * len(cells), "\n"])
            self.row = None
        if tag == "table" and self.tables and not self._skip_depth:
            self.row, self.header = self.tables.pop()
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data.strip()
            return
        if not self._skip_depth and self.row:
            self.row[-1].append(data)
        elif self._skip_depth == 0 and data.strip():
            self.parts.append(re.sub(r"[ \t]+", " ", data.strip()))

    def text(self) -> str:
        joined = "".join(
            part if part == "\n" else part + " " for part in self.parts
        )
        lines = [line.strip() for line in joined.split("\n")]
        return "\n".join(line for line in lines if line)


def decode_bytes(raw: bytes, path: Path, warnings: list[str]) -> str:
    """先试 UTF-8，失败再试 GB18030（T6：KB-062 是 GBK 导出）。"""
    # BOM 会挡住 Markdown 首行元数据，进而丢失版本关系。旧导出仍需兼容 GB18030。
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    warnings.append("%s：UTF-8 与 GB18030 都解不开，按替换字符读入" % path.name)
    return raw.decode("utf-8", errors="replace")


def parse_front_matter(text: str) -> tuple[dict, str]:
    """极简 YAML 头解析：`key: value` 与 `key: [a, b]`，够用且不引依赖。"""
    match = _FRONT_MATTER.match(text)
    if not match:
        return {}, text
    meta: dict = {}
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            meta[key.strip()] = [
                item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()
            ]
        else:
            meta[key.strip()] = value.strip().strip("'\"")
    return meta, text[match.end():]


def _as_date(value) -> Optional[date]:
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    match = _ANY_DATE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _effective_from_body(text: str) -> Optional[date]:
    """没有 YAML 头时，从正文里认生效日期。"""
    for pattern in _EFFECTIVE_PATTERNS:
        match = pattern.search(text)
        if match:
            try:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            except ValueError:
                continue
    mail = _EMAIL_DATE.search(text)
    if mail:
        parts = mail.group(1).replace(",", " ").split()
        day = month = year = None
        for token in parts:
            low = token.lower()[:3]
            if low in _MONTHS:
                month = _MONTHS.index(low) + 1
            elif token.isdigit() and len(token) == 4:
                year = int(token)
            elif token.isdigit() and len(token) <= 2:
                day = int(token)
        if day and month and year:
            return date(year, month, day)
    match = _ANY_DATE.search(text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _title_from_body(text: str, fallback: str) -> str:
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        if not stripped or set(stripped) <= set("=-*_ "):
            continue
        if stripped.startswith(("From:", "To:", "Cc:", "Date:")):
            continue
        if stripped.startswith("Subject:"):
            return stripped.split(":", 1)[1].strip()
        if stripped.startswith("标题：") or stripped.startswith("标题:"):
            return stripped.split("：", 1)[-1].split(":", 1)[-1].strip()
        return stripped[:80]
    return fallback


def load_document(path: Path) -> Optional[Document]:
    """读一个文件。不是知识库文档（没有 KB 编号）时返回 None。"""
    warnings: list[str] = []
    raw = path.read_bytes()
    text = decode_bytes(raw, path, warnings)
    suffix = path.suffix.lower()
    fmt = {".md": "md", ".markdown": "md", ".txt": "txt"}.get(suffix, "html")

    # 导出格式会变，版本声明始终优先于从正文推断的值。
    meta, text = parse_front_matter(text.replace("\r\n", "\n"))
    if fmt == "html":
        parser = _VisibleText()
        parser.feed(text)
        parser.close()
        text = parser.text()
        # 连字符可能属于编号，HTMLParser 已解码实体。
        meta.setdefault("title", parser.title.strip())

    # 文件名是 API 的稳定标识，复制文档后头部编号可能仍指向旧文件。
    match = _DOC_ID.match(path.name)
    if not match:
        return None
    doc_id = match.group(1)

    if meta.get("doc_id") and meta["doc_id"] != doc_id:
        warnings.append(f"{doc_id} 与头部编号 {meta['doc_id']} 不一致，使用文件名")
    declared = meta.get("stores")
    if isinstance(declared, str):
        declared = [declared.strip()] if declared.strip() else []
    # 只认明确指向本篇的被动声明，避免把引用的其他旧通知当成本篇。
    link = re.search(r"本(?:通知|规定|文档|手册|政策|办法|公告|文件|制度)\s*已被\s*(KB-\d+)\s*(?:取代|替代|替换)", text)
    successor = meta.get("superseded_by", link[1] if link and link[1] != doc_id else None)
    if successor == doc_id:
        warnings.append(f"{doc_id} 接替编号指向自身，已忽略")
        successor = None
    # 只有省略字段才从正文提取弱线索。显式空列表不适用于任何具体门店。
    stores = declared if declared is not None else _sorted_unique(_STORE_CODE.findall(text))
    # 正文明说本篇已被取代时，不能因接替文件缺失而恢复为现行。
    default_status = "已废止" if link and link[1] == successor else "现行"
    doc_type = str(meta.get("type") or "").strip()
    if not doc_type:
        doc_type = _guess_type(path.name, text)
    return Document(
        doc_id=doc_id,
        title=str(meta.get("title") or _title_from_body(text, path.stem)).strip(),
        text=text.strip("\n"),
        path=path,
        fmt=fmt,
        doc_type=doc_type,
        status=str(meta.get("status") or default_status).strip(),
        effective_from=_as_date(meta.get("effective_from")) or _effective_from_body(text),
        superseded_by=str(successor).strip() if successor else None,
        stores=[s.upper() for s in stores],
        stores_explicit=declared is not None,
        updated_at=_as_date(meta.get("updated_at")),
        warnings=warnings,
    )


def _sorted_unique(values) -> list[str]:
    return sorted({value.upper() for value in values})


def _guess_type(filename: str, text: str) -> str:
    head = filename + " " + text[:200]
    for marker in ("周报", "通知", "政策", "手册", "纪要", "报告", "FAQ", "档案"):
        if marker in head:
            return marker
    return "文档"


def document_paths(kb_dir: Path):
    """加载器和缓存哈希共用遍历规则，防止新格式能加载却无法触发重建。"""
    for path in sorted(kb_dir.rglob("*")):
        if path.is_file() and not path.name.startswith(".") and (
            path.suffix.lower() in SUPPORTED_SUFFIXES or _DOC_ID.match(path.name)
        ):
            yield path


def load_knowledge_base(kb_dir: Path) -> tuple[list[Document], list[str]]:
    """加载整个知识库目录，返回（文档列表，告警列表）。"""
    documents: list[Document] = []
    warnings: list[str] = []
    seen: dict[str, Document] = {}

    def priority(doc):
        # 同号只能索引一份。优先现行，再比较日期，同分沿用稳定路径顺序。
        current = not doc.superseded_by and doc.status not in RETIRED
        return current, doc.updated_at or doc.effective_from or date.min

    if not kb_dir.exists():
        return documents, ["知识库目录不存在：%s" % kb_dir]
    for path in document_paths(kb_dir):
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            warnings.append("跳过不支持的格式：" + path.name)
            continue
        document = load_document(path)
        if document is None:
            warnings.append("跳过没有 KB 编号的文件：%s" % path.name)
            continue
        warnings.extend(document.warnings)
        old = seen.get(document.doc_id)
        if old:
            winner = max((old, document), key=priority)
            warnings.append(f"doc_id 重复：{document.doc_id} {old.path.name} 与 {path.name}，保留 {winner.path.name}")
            document = winner
        seen[document.doc_id] = document
    for doc in seen.values():
        if doc.superseded_by and doc.superseded_by not in seen:
            warnings.append(f"{doc.doc_id} 的接替文档 {doc.superseded_by} 缺失，请核对版本")
    return list(seen.values()), warnings
