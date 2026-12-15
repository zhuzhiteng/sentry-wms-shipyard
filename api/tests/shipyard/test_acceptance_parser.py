"""Best-effort parsing of paper arrival acceptance sheets."""

from services.shipyard.acceptance_parser import (
    parse_acceptance_lines,
    parse_acceptance_text,
)

SHEET_LINES = [
    "到货验收单",
    "验收单号：YS-2026-0001",
    "送货单号：0929501",
    "供应商：测试船舶配件有限公司",
    "送货人：张三",
    "工程号：H9001",
    "项目号：P-2026-01",
    "采购员：李四",
    "PO号：SWS202600001",
    "是否加急：是",
    "序号",
    "物料编码",
    "物料名称",
    "规格型号",
    "单位",
    "供货数量",
    "订购数量",
    "合格数量",
    "不合格数量",
    "不合格原因",
    "存放位置",
    "1",
    "MAT-001",
    "舾装件",
    "S-100",
    "件",
    "6",
    "6",
    "5",
    "1",
    "表面锈蚀",
    "A-01",
    "合计",
    "6",
]


def test_parses_single_fields_and_item_row():
    parsed = parse_acceptance_lines(SHEET_LINES)

    fields = parsed["fields"]
    assert fields["acceptance_no"] == "YS-2026-0001"
    assert fields["delivery_note_no"] == "0929501"
    assert fields["supplier"] == "测试船舶配件有限公司"
    assert fields["delivered_by"] == "张三"
    assert fields["engineering_no"] == "H9001"
    assert fields["project_no"] == "P-2026-01"
    assert fields["buyer"] == "李四"
    assert fields["po_no"] == "SWS202600001"
    assert fields["urgent"] is True

    assert len(parsed["items"]) == 1
    item = parsed["items"][0]
    assert item["material_code"] == "MAT-001"
    assert item["item_name"] == "舾装件"
    assert item["item_spec"] == "S-100"
    assert item["unit"] == "件"
    assert item["supplied_quantity"] == 6
    assert item["ordered_quantity"] == 6
    assert item["qualified_quantity"] == 5
    assert item["unqualified_quantity"] == 1
    assert item["unqualified_reason"] == "表面锈蚀"
    assert item["storage_location"] == "A-01"
    assert parsed["warnings"] == []


def test_unrecognized_text_returns_empty_fields_and_warnings():
    parsed = parse_acceptance_text("这是一张无法识别的照片\n请重新拍摄")

    assert parsed["items"] == []
    assert parsed["warnings"]
    assert all(value is None for value in parsed["fields"].values())


def test_rows_are_aligned_by_the_header_even_with_ignored_columns():
    parsed = parse_acceptance_lines(
        [
            "物料编码",
            "物料名称",
            "单位",
            "数量",
            "存放位置",
            "MAT-002",
            "托架",
            "件",
            "10.000",
            "B-02",
            "MAT-003",
            "垫片",
            "件",
            "4",
            "B-03",
        ]
    )

    assert [item["material_code"] for item in parsed["items"]] == [
        "MAT-002",
        "MAT-003",
    ]
    assert parsed["items"][0]["supplied_quantity"] == 10
    assert parsed["items"][1]["storage_location"] == "B-03"


def test_incomplete_trailing_row_is_reported_not_fatal():
    parsed = parse_acceptance_lines(
        [
            "物料编码",
            "物料名称",
            "单位",
            "数量",
            "MAT-004",
            "支架",
            "件",
        ]
    )

    assert parsed["items"] == []
    assert any("无法组成完整行" in warning for warning in parsed["warnings"])
