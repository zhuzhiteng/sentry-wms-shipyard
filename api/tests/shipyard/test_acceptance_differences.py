"""Acceptance sheet vs inbound manifest differences (B20).

The endpoint is read-only, so the fixtures write the two sides directly:
a manifest created through the preview upload (to satisfy every NOT NULL
column) has its lines replaced with hand-built rows, and the acceptance
sheet is inserted with a hand-built ``parsed`` payload. No OCR is involved.
"""

import hashlib
import json
import uuid

from db_test_context import get_raw_connection

from shipyard.helpers import manifest_bytes, upload_manifest

ACCEPTANCE_URL = "/api/shipyard/inbound/acceptance-sheets"


def _sql(sql, params=()):
    conn = get_raw_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description is not None else None
    finally:
        cur.close()


def _create_manifest(client, headers):
    response = upload_manifest(
        client,
        headers,
        manifest_bytes(),
        manifest_no=f"IN-B20-{uuid.uuid4().hex[:8]}",
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["manifest"]["manifest_id"]


def _replace_lines(manifest_id, rows):
    """rows: (material_code, item_name, item_spec, declared_quantity)."""
    _sql("DELETE FROM shipyard_inbound_lines WHERE manifest_id = %s", (manifest_id,))
    for index, (material_code, item_name, item_spec, quantity) in enumerate(rows, 1):
        _sql(
            "INSERT INTO shipyard_inbound_lines "
            "(manifest_id, source_row_no, ship_no, item_name, item_spec, "
            " material_code, declared_quantity) "
            "VALUES (%s, %s, 'H9001', %s, %s, %s, %s)",
            (manifest_id, str(index), item_name, item_spec, material_code, quantity),
        )


def _item(material_code, supplied, *, name=None, spec=None, qualified=None):
    return {
        "material_code": material_code,
        "item_name": name,
        "item_spec": spec,
        "unit": "件",
        "supplied_quantity": supplied,
        "ordered_quantity": supplied,
        "qualified_quantity": qualified,
        "unqualified_quantity": 0,
        "unqualified_reason": None,
        "storage_location": None,
    }


def _create_sheet(*, manifest_id, items, warehouse_id=1):
    parsed = {"fields": {}, "items": items, "warnings": []}
    sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    rows = _sql(
        "INSERT INTO shipyard_acceptance_sheets "
        "(warehouse_id, manifest_id, parsed, ocr_status, file_name, "
        " content_type, file_size, file_sha256, file_bytes, uploaded_by) "
        "VALUES (%s, %s, %s::jsonb, 'OK', 'sheet.png', 'image/png', 3, %s, %s, "
        " 'b20-test') "
        "RETURNING sheet_id",
        (warehouse_id, manifest_id, json.dumps(parsed), sha, b"png"),
    )
    return str(rows[0][0])


def _differences(client, headers, sheet_id):
    return client.get(f"{ACCEPTANCE_URL}/{sheet_id}/differences", headers=headers)


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"diff-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    response = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} diff",
            "role": role,
            "warehouse_ids": warehouse_ids,
        },
        headers=admin_headers,
    )
    assert response.status_code == 201, response.get_json()
    user_id = response.get_json()["user_id"]
    permissions = client.put(
        f"/api/admin/users/{user_id}/permissions",
        json={"page_keys": page_keys},
        headers=admin_headers,
    )
    assert permissions.status_code == 200, permissions.get_json()
    return _login(client, username, password)


def test_identical_sheet_and_manifest_have_no_comparisons(client, auth_headers):
    manifest_id = _create_manifest(client, auth_headers)
    _replace_lines(manifest_id, [("MAT-001", "舾装件", "S-100", 10)])
    sheet_id = _create_sheet(
        manifest_id=manifest_id,
        items=[_item("MAT-001", 10, name="舾装件", spec="S-100")],
    )

    response = _differences(client, auth_headers, sheet_id)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["matched_manifest"]["manifest_id"] == manifest_id
    assert body["comparisons"] == []
    assert body["totals"] == {
        "manifest_quantity": "10.000",
        "sheet_quantity": "10.000",
        "difference": "0.000",
        "mismatch_count": 0,
    }
    assert body["warnings"] == []


def test_reports_missing_extra_and_mismatched_quantities(client, auth_headers):
    manifest_id = _create_manifest(client, auth_headers)
    _replace_lines(
        manifest_id,
        [
            ("MAT-001", "舾装件", "S-100", 10),
            ("MAT-002", "托架", "S-200", 5),
        ],
    )
    sheet_id = _create_sheet(
        manifest_id=manifest_id,
        items=[
            _item("MAT-001", 8, name="舾装件", spec="S-100"),
            _item("MAT-003", 2, name="扶梯", spec="S-300"),
        ],
    )

    response = _differences(client, auth_headers, sheet_id)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert [row["type"] for row in body["comparisons"]] == [
        "MISSING_IN_SHEET",
        "EXTRA_IN_SHEET",
        "QUANTITY_MISMATCH",
    ]
    missing, extra, mismatch = body["comparisons"]
    assert missing["key"] == "MAT-002"
    assert missing["material_code"] == "MAT-002"
    assert missing["item_name"] == "托架"
    assert missing["manifest_quantity"] == "5.000"
    assert missing["sheet_quantity"] == "0.000"
    assert missing["difference"] == "-5.000"
    assert extra["key"] == "MAT-003"
    assert extra["manifest_quantity"] == "0.000"
    assert extra["difference"] == "2.000"
    assert mismatch["key"] == "MAT-001"
    assert mismatch["manifest_quantity"] == "10.000"
    assert mismatch["sheet_quantity"] == "8.000"
    assert mismatch["difference"] == "-2.000"
    assert body["totals"] == {
        "manifest_quantity": "15.000",
        "sheet_quantity": "10.000",
        "difference": "-5.000",
        "mismatch_count": 3,
    }


def test_aggregates_repeated_material_codes_with_trim_and_upper(
    client,
    auth_headers,
):
    manifest_id = _create_manifest(client, auth_headers)
    _replace_lines(
        manifest_id,
        [
            (" mat-001 ", "舾装件", "S-100", 3),
            ("MAT-001", "舾装件", "S-100", 4),
        ],
    )
    sheet_id = _create_sheet(
        manifest_id=manifest_id,
        items=[
            _item("mat-001", 5, name="舾装件", spec="S-100"),
            _item(" MAT-001 ", 2, name="舾装件", spec="S-100"),
        ],
    )

    response = _differences(client, auth_headers, sheet_id)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["comparisons"] == []
    assert body["totals"] == {
        "manifest_quantity": "7.000",
        "sheet_quantity": "7.000",
        "difference": "0.000",
        "mismatch_count": 0,
    }


def test_rows_without_material_code_match_on_name_and_spec(
    client,
    auth_headers,
):
    manifest_id = _create_manifest(client, auth_headers)
    _replace_lines(manifest_id, [(None, "舾装件", "S-100", 4)])
    sheet_id = _create_sheet(
        manifest_id=manifest_id,
        items=[_item(None, 4, name="舾装件", spec="S-200")],
    )

    response = _differences(client, auth_headers, sheet_id)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert [row["type"] for row in body["comparisons"]] == [
        "MISSING_IN_SHEET",
        "EXTRA_IN_SHEET",
    ]
    missing, extra = body["comparisons"]
    assert missing["key"] == "舾装件|S-100"
    assert missing["material_code"] is None
    assert missing["difference"] == "-4.000"
    assert extra["key"] == "舾装件|S-200"
    assert extra["material_code"] is None
    assert extra["difference"] == "4.000"


def test_missing_supplied_quantity_falls_back_to_qualified(
    client,
    auth_headers,
):
    manifest_id = _create_manifest(client, auth_headers)
    _replace_lines(manifest_id, [("MAT-001", "舾装件", "S-100", 7)])
    sheet_id = _create_sheet(
        manifest_id=manifest_id,
        items=[
            _item(
                "MAT-001",
                None,
                name="舾装件",
                spec="S-100",
                qualified=7,
            )
        ],
    )

    response = _differences(client, auth_headers, sheet_id)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["comparisons"] == []
    assert body["totals"]["sheet_quantity"] == "7.000"
    assert body["totals"]["difference"] == "0.000"
    assert body["warnings"] == ["部分行使用合格数量代替供货量"]


def test_sheet_without_manifest_reports_no_comparison(client, auth_headers):
    sheet_id = _create_sheet(manifest_id=None, items=[_item("MAT-001", 3)])

    response = _differences(client, auth_headers, sheet_id)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["matched_manifest"] is None
    assert body["comparisons"] == []
    assert body["totals"] == {
        "manifest_quantity": "0.000",
        "sheet_quantity": "0.000",
        "difference": "0.000",
        "mismatch_count": 0,
    }
    assert body["warnings"] == ["该验收单未匹配到入库清单"]


def test_cross_warehouse_and_unknown_sheets_are_not_found(
    client,
    auth_headers,
):
    manifest_id = _create_manifest(client, auth_headers)
    _replace_lines(manifest_id, [("MAT-001", "舾装件", "S-100", 10)])
    foreign_sheet_id = _create_sheet(
        manifest_id=manifest_id,
        items=[_item("MAT-001", 10, name="舾装件", spec="S-100")],
        warehouse_id=2,
    )

    warehouse_one_receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["inbound"],
        warehouse_ids=[1],
    )

    denied = _differences(client, warehouse_one_receiver, foreign_sheet_id)
    assert denied.status_code == 404
    assert denied.get_json()["error"] == "acceptance_sheet_not_found"

    missing = _differences(client, auth_headers, uuid.uuid4())
    assert missing.status_code == 404
    assert missing.get_json()["error"] == "acceptance_sheet_not_found"
