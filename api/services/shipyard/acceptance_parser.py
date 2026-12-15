"""Best-effort parsing of OCR text from a paper arrival acceptance sheet."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# Single-value header fields of the paper sheet. Aliases are matched longest
# first, so "验收单编号" wins over "验收单号".
SINGLE_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "acceptance_no": ("到货验收单号", "验收单编号", "验收单号", "验收编号", "验收单"),
    "delivery_note_no": ("送货单编号", "送货单号", "送检单号", "发货单号"),
    "supplier": ("供货单位", "供应商名称", "供应商", "供货商", "供方", "厂家名称"),
    "delivered_by": ("送货人", "送货员", "交货人", "送检人"),
    "engineering_no": ("工程编号", "工程号"),
    "project_no": ("项目编号", "项目号"),
    "buyer": ("采购员", "采购人", "买方", "需方"),
    "po_no": ("采购订单号", "PO编号", "PO号", "PO NO"),
    "urgent": ("是否加急", "加急件", "加急"),
}

# Columns of the item table. The order inside a row comes from the OCR header
# row, never from this mapping.
ITEM_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "material_code": ("物料编码", "物料编号", "物料代码", "物料号", "物资编码"),
    "item_name": ("物料名称", "物资名称", "品名", "名称"),
    "item_spec": ("规格型号", "型号规格", "规格", "型号"),
    "unit": ("计量单位", "单位"),
    "supplied_quantity": ("供货数量", "送货数量", "到货数量", "实到数量", "数量"),
    "ordered_quantity": ("订购数量", "订单数量", "采购数量"),
    "qualified_quantity": ("合格数量", "合格数"),
    "unqualified_quantity": ("不合格数量", "不合格数"),
    "unqualified_reason": ("不合格原因", "不合格说明", "差异原因", "异常原因"),
    "storage_location": ("存放位置", "存放库位", "存储位置", "库位", "仓位"),
}

ITEM_FIELDS = tuple(ITEM_FIELD_ALIASES)
SINGLE_FIELDS = tuple(SINGLE_FIELD_ALIASES)

# Columns that appear in real sheets but are not part of the payload; they are
# still consumed so the remaining cells stay aligned with the header.
_IGNORED_COLUMNS = frozenset(
    {
        "序号",
        "项次",
        "行号",
        "备注",
        "说明",
        "单价",
        "金额",
        "重量",
        "总数",
    }
)

_STOP_PREFIXES = (
    "合计",
    "总计",
    "小计",
    "备注",
    "说明",
    "收货人",
    "检验",
    "签收",
    "签字",
    "日期",
    "制单",
    "审核",
    "仓管",
)

_TRUTHY = frozenset({"是", "y", "yes", "true", "1", "加急", "紧急"})
_FALSY = frozenset({"否", "n", "no", "false", "0", "普通", "不加急"})

_QUANTITY_SUFFIX = re.compile(r"(件|个|套|台|只|kg|KG|千克|米|m|M)$")
_NUMERIC_CELL = re.compile(r"^[\d.,]+$")


def _normalize(value: str) -> str:
    """NFKC-compact a cell so full-width digits and colons compare equal."""

    return unicodedata.normalize("NFKC", value or "").replace("\u3000", " ").strip()


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", _normalize(value)).strip(":：=|")


def _single_alias_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for field, aliases in SINGLE_FIELD_ALIASES.items():
        for alias in aliases:
            mapping[_compact(alias)] = field
    return mapping


def _item_alias_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for field, aliases in ITEM_FIELD_ALIASES.items():
        for alias in aliases:
            mapping[_compact(alias)] = field
    return mapping


_SINGLE_BY_ALIAS = _single_alias_map()
_ITEM_BY_ALIAS = _item_alias_map()


def _split_cells(line: str) -> list[str]:
    """Split an OCR line into cells when the provider joined a row in one line."""

    normalized = _normalize(line)
    if not normalized:
        return []
    parts = [
        part.strip()
        for part in re.split(r"\t+|\s{2,}|\s*\|\s*", normalized)
        if part.strip()
    ]
    if len(parts) > 1:
        return parts
    # "10 10 9 1" is a row of numeric cells even though it uses single spaces.
    tokens = normalized.split(" ")
    if len(tokens) > 3 and all(_NUMERIC_CELL.match(token) for token in tokens):
        return tokens
    return [normalized]


def _quantity(value: Any) -> int | float | None:
    if value is None:
        return None
    cleaned = _normalize(str(value)).replace(",", "").replace("，", "")
    cleaned = _QUANTITY_SUFFIX.sub("", cleaned).strip()
    if not cleaned:
        return None
    try:
        number = float(cleaned)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def _text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = _normalize(str(value))
    return cleaned or None


def _parse_urgent(value: str) -> bool:
    token = _compact(value).casefold()
    return token in _TRUTHY


def _looks_like_header(cell: str) -> bool:
    compact = _compact(cell)
    return compact in _ITEM_BY_ALIAS or compact in _IGNORED_COLUMNS


def _find_header_columns(cells: list[str]) -> tuple[list[str | None], int, int] | None:
    """Locate the widest run of consecutive table header cells."""

    best: tuple[list[str | None], int, int] | None = None
    start = 0
    while start < len(cells):
        if not _looks_like_header(cells[start]):
            start += 1
            continue
        end = start
        columns: list[str | None] = []
        while end < len(cells) and _looks_like_header(cells[end]):
            compact = _compact(cells[end])
            columns.append(_ITEM_BY_ALIAS.get(compact))
            end += 1
        recognized = sum(1 for column in columns if column)
        if recognized >= 4 and (best is None or recognized > sum(1 for c in best[0] if c)):
            best = (columns, start, end)
        start = end
    return best


def _extract_single_fields(lines: list[str]) -> tuple[dict[str, Any], list[str]]:
    fields: dict[str, Any] = {field: None for field in SINGLE_FIELDS}
    warnings: list[str] = []
    for index, line in enumerate(lines):
        compact = _compact(line)
        field = _SINGLE_BY_ALIAS.get(compact)
        value = ""
        if field:
            # A bare label ("送货单号") puts its value on the following line,
            # unless that line is itself a label or a table header cell.
            if index + 1 < len(lines):
                following = _compact(lines[index + 1])
                if (
                    following not in _SINGLE_BY_ALIAS
                    and not _looks_like_header(lines[index + 1])
                ):
                    value = lines[index + 1]
        else:
            match = re.match(r"^([^:：]{2,16})\s*[:：=]\s*(.+)$", _normalize(line))
            if match:
                field = _SINGLE_BY_ALIAS.get(_compact(match.group(1)))
                value = match.group(2)
        if field is None or not value:
            continue
        if field == "urgent":
            fields["urgent"] = _parse_urgent(value)
            continue
        cleaned = _text_or_none(value)
        if not cleaned:
            continue
        if fields[field] and fields[field] != cleaned:
            warnings.append(f"字段 {field} 出现多个取值，保留首个“{fields[field]}”")
            continue
        fields[field] = cleaned
    return fields, warnings


def _coerce_item_row(row: dict[str | None, str | None]) -> dict[str, Any]:
    item: dict[str, Any] = {}
    for field in ITEM_FIELDS:
        raw = row.get(field)
        if field in {
            "supplied_quantity",
            "ordered_quantity",
            "qualified_quantity",
            "unqualified_quantity",
        }:
            item[field] = _quantity(raw)
        else:
            item[field] = _text_or_none(raw)
    return item


def _row_anchor(columns: list[str | None], header_cells: list[str]):
    """Return a predicate marking the first cell of each detail row.

    A leading "序号"/"项次"/"行号" column makes every small integer a row
    start, which keeps rows apart even when OCR drops an empty cell.
    """

    if not columns or columns[0] is not None:
        return None
    first_header = _compact(header_cells[0]) if header_cells else ""
    if first_header not in {"序号", "项次", "行号"}:
        return None
    return lambda cell: bool(re.fullmatch(r"\d{1,4}", _compact(cell)))


def _split_rows(
    columns: list[str | None],
    header_cells: list[str],
    cells: list[str],
) -> tuple[list[list[str]], int]:
    width = len(columns)
    anchor = _row_anchor(columns, header_cells)
    if anchor is None:
        complete = len(cells) - len(cells) % width
        rows = [cells[start : start + width] for start in range(0, complete, width)]
        return rows, len(cells) - complete
    rows: list[list[str]] = []
    current: list[str] = []
    for cell in cells:
        starts_row = anchor(cell)
        if starts_row and (not current or len(current) >= width):
            if current:
                rows.append(current)
            current = [cell]
        elif current:
            # A bare integer inside a row (quantity) is not a new row.
            current.append(cell)
    if current:
        rows.append(current)
    return rows, 0


def _parse_items(
    cells: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    if not cells:
        warnings.append("未识别到验收单明细文字")
        return [], warnings
    located = _find_header_columns(cells)
    if located is None:
        warnings.append("未识别到验收单明细表头，明细未解析")
        return [], warnings
    columns, _start, end = located
    width = len(columns)
    body: list[str] = []
    for cell in cells[end:]:
        if _compact(cell).startswith(_STOP_PREFIXES):
            break
        body.append(cell)
    if not body:
        warnings.append("表头之后没有明细行")
        return [], warnings
    rows, remainder = _split_rows(columns, cells[_start:end], body)
    if remainder:
        warnings.append(f"明细区末尾有 {remainder} 个单元格无法组成完整行")
    items: list[dict[str, Any]] = []
    for index, row_cells in enumerate(rows, start=1):
        if len(row_cells) != width:
            warnings.append(
                f"明细第 {index} 行有 {len(row_cells)} 个单元格，"
                f"表头为 {width} 列，已按左对齐解析"
            )
        row: dict[str | None, str | None] = {}
        for column, cell in zip(columns, row_cells):
            if column is None:
                continue
            row.setdefault(column, cell)
        item = _coerce_item_row(row)
        if not any(value is not None for value in item.values()):
            continue
        items.append(item)
    if not items:
        warnings.append("明细行内容为空，未解析出明细")
    return items, warnings


def parse_acceptance_lines(lines: list[str]) -> dict[str, Any]:
    """Parse OCR lines into single-value fields, item rows and warnings."""

    raw_lines = [normalized for normalized in (_normalize(line) for line in lines) if normalized]
    cells: list[str] = []
    for line in raw_lines:
        cells.extend(_split_cells(line))
    fields, warnings = _extract_single_fields(raw_lines)
    items, item_warnings = _parse_items(cells)
    warnings.extend(item_warnings)
    return {
        "fields": fields,
        "items": items,
        "warnings": warnings,
    }


def parse_acceptance_text(raw_text: str) -> dict[str, Any]:
    return parse_acceptance_lines((raw_text or "").splitlines())
