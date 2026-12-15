"""Manual formal-outbound manifest entry point (B22)."""

import re
import uuid

import pytest

from db_test_context import get_raw_connection
from shipyard.helpers import create_binding

URL = "/api/shipyard/outbound/manual-manifests"
DETAIL_URL = "/api/shipyard/outbound/formal-manifests"
AUDIT_ACTION = "SHIPYARD_OUTBOUND_MANIFEST_MANUAL"


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _line(**overrides):
    line = {
        "ship_no": "H9401",
        "engineering_no": "H9401",
        "production_drawing_no": "D-001",
        "manufacturer_name": "测试船舶配件有限公司",
        "material_code": " MAT-9401 ",
        "item_name": "船用支架",
        "item_spec": "S-100",
        "demand_quantity": "4.5",
        "unit": "件",
        "demand_date": "2026-10-27",
        "expected_pallet_count": 2,
    }
    line.update(overrides)
    return line


def _body(**overrides):
    body = {
        "warehouse_id": 1,
        "factory_shipment_no": "CX-MANUAL-001",
        "lines": [_line()],
    }
    body.update(overrides)
    return body


def _create(client, headers, **overrides):
    return client.post(URL, json=_body(**overrides), headers=headers)


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"manual-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} manual",
            "role": role,
            "warehouse_ids": warehouse_ids,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.get_json()
    permissions = client.put(
        f"/api/admin/users/{created.get_json()['user_id']}/permissions",
        json={"page_keys": page_keys},
        headers=admin_headers,
    )
    assert permissions.status_code == 200, permissions.get_json()
    return _login(client, username, password)


def test_creates_parsed_manifest_with_one_line(client, auth_headers):
    response = _create(client, auth_headers, manifest_no="MO-TEST-0001")

    assert response.status_code == 201, response.get_json()
    payload = response.get_json()
    manifest = payload["manifest"]
    assert manifest["status"] == "PARSED"
    assert manifest["manifest_no"] == "MO-TEST-0001"
    assert manifest["factory_shipment_no"] == "CX-MANUAL-001"
    assert manifest["warehouse_id"] == 1
    assert manifest["source_file_name"] == "manual-MO-TEST-0001.json"
    assert manifest["source_template_version"] == "manual-v1"
    assert manifest["metadata"] == {"source": "MANUAL"}
    assert re.fullmatch(r"[0-9a-f]{64}", manifest["source_file_sha256"])
    assert payload["order"] is None

    line = payload["lines"][0]
    assert line["source_row_no"] == "1"
    assert line["material_code"] == "MAT-9401"
    assert line["item_name"] == "船用支架"
    assert line["item_spec"] == "S-100"
    assert line["demand_quantity"] == "4.500"
    assert line["unit"] == "件"
    assert line["demand_date"] == "2026-10-27"
    assert line["expected_pallet_count"] == 2
    assert line["expected_tag_suffixes"] == []
    assert line["raw_data"] == {"source": "MANUAL"}

    rows = _sql(
        """
        SELECT project_binding_id, status, ticket_no,
               demand_quantity::text, engineering_no
          FROM shipyard_outbound_manifest_lines
         WHERE manifest_id = %s::uuid
        """,
        (manifest["manifest_id"],),
    )
    assert len(rows) == 1
    assert rows[0][0] is None
    assert rows[0][1] == "PENDING"
    assert rows[0][2] is None
    assert rows[0][3] == "4.500"
    assert rows[0][4] == "H9401"


def test_manifest_no_is_generated_when_omitted(client, auth_headers):
    first = _create(client, auth_headers)
    second = _create(client, auth_headers)

    assert first.status_code == 201, first.get_json()
    assert second.status_code == 201, second.get_json()
    first_no = first.get_json()["manifest"]["manifest_no"]
    second_no = second.get_json()["manifest"]["manifest_no"]
    assert re.fullmatch(r"MO-\d{8}-[0-9a-f]{8}", first_no)
    assert re.fullmatch(r"MO-\d{8}-[0-9a-f]{8}", second_no)
    assert first_no != second_no


def test_detail_endpoint_returns_creation_payload(client, auth_headers):
    created = _create(client, auth_headers, manifest_no="MO-TEST-0002")
    assert created.status_code == 201, created.get_json()
    manifest_id = created.get_json()["manifest"]["manifest_id"]

    detail = client.get(f"{DETAIL_URL}/{manifest_id}", headers=auth_headers)

    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json() == created.get_json()


def test_manual_manifest_is_confirmable_with_the_existing_endpoint(
    client,
    auth_headers,
):
    create_binding(client, auth_headers, "H9402")
    created = _create(
        client,
        auth_headers,
        manifest_no="MO-TEST-0003",
        lines=[_line(ship_no="H9402", engineering_no="H9402")],
    )
    assert created.status_code == 201, created.get_json()
    manifest_id = created.get_json()["manifest"]["manifest_id"]

    confirmed = client.post(
        f"{DETAIL_URL}/{manifest_id}/confirm",
        json={},
        headers=auth_headers,
    )

    assert confirmed.status_code == 200, confirmed.get_json()
    order_payload = confirmed.get_json()
    assert order_payload["order"]["outbound_order_id"]
    # No stock was received, so the whole line stays a shortage instead of
    # failing: the manual path must not depend on inventory being present.
    assert order_payload["summary"]["shortage_line_count"] == 1

    detail = client.get(f"{DETAIL_URL}/{manifest_id}", headers=auth_headers)
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["manifest"]["status"] == "CONFIRMED"
    assert detail.get_json()["order"]["outbound_order_id"] == (
        order_payload["order"]["outbound_order_id"]
    )


def test_manual_manifest_has_no_source_file(client, auth_headers):
    created = _create(client, auth_headers, manifest_no="MO-TEST-0004")
    manifest_id = created.get_json()["manifest"]["manifest_id"]

    response = client.get(f"{DETAIL_URL}/{manifest_id}/file", headers=auth_headers)

    assert response.status_code == 404, response.get_json()


@pytest.mark.parametrize(
    "payload",
    [
        {"warehouse_id": 1, "lines": [_line()]},
        _body(lines=[]),
        _body(lines=[_line(demand_quantity=0)]),
        _body(lines=[_line(demand_quantity="-1")]),
        _body(lines=[_line(demand_quantity="1.2345")]),
        _body(lines=[_line(material_code="   ")]),
        _body(lines=[_line(unknown_field=1)]),
        _body(unknown="x"),
        _body(
            lines=[
                {key: value for key, value in _line().items() if key != "ship_no"}
            ]
        ),
    ],
)
def test_invalid_bodies_answer_422(client, auth_headers, payload):
    response = client.post(URL, json=payload, headers=auth_headers)

    assert response.status_code == 422, response.get_json()
    body = response.get_json()
    assert body["error"] == "validation_error"
    assert body["details"]


def test_duplicate_manifest_no_answers_409(client, auth_headers):
    first = _create(client, auth_headers, manifest_no="MO-TEST-0005")
    assert first.status_code == 201, first.get_json()

    second = _create(client, auth_headers, manifest_no="MO-TEST-0005")

    assert second.status_code == 409, second.get_json()
    body = second.get_json()
    assert body["error"] == "outbound_manifest_no_conflict"
    assert body["manifest_id"] == first.get_json()["manifest"]["manifest_id"]
    rows = _sql(
        """
        SELECT COUNT(*)
          FROM shipyard_outbound_manifests
         WHERE manifest_no = %s
        """,
        ("MO-TEST-0005",),
    )
    assert rows[0][0] == 1


@pytest.mark.parametrize("warehouse_id", ["abc", "", True, 1.5])
def test_malformed_warehouse_id_answers_400(client, auth_headers, warehouse_id):
    response = _create(client, auth_headers, warehouse_id=warehouse_id)

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "invalid_warehouse_id"


def test_missing_warehouse_id_answers_400(client, auth_headers):
    payload = _body()
    payload.pop("warehouse_id")

    response = client.post(URL, json=payload, headers=auth_headers)

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "invalid_warehouse_id"


def test_unknown_warehouse_answers_400(client, auth_headers):
    response = _create(client, auth_headers, warehouse_id=999999)

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "invalid_warehouse_id"


def test_cross_warehouse_creation_is_denied(client, auth_headers):
    headers = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )

    response = _create(client, headers, warehouse_id=2, manifest_no="MO-TEST-0006")

    assert response.status_code == 403, response.get_json()


def test_writes_one_audit_row(client, auth_headers):
    created = _create(
        client,
        auth_headers,
        manifest_no="MO-TEST-0007",
        lines=[_line(), _line(material_code="MAT-9402", item_name="船用垫板")],
    )
    assert created.status_code == 201, created.get_json()
    manifest = created.get_json()["manifest"]

    rows = _sql(
        """
        SELECT action_type, entity_type, warehouse_id, details
          FROM audit_log
         WHERE action_type = %s
           AND details->>'manifest_id' = %s
        """,
        (AUDIT_ACTION, manifest["manifest_id"]),
    )

    assert len(rows) == 1
    assert rows[0][0] == AUDIT_ACTION
    assert rows[0][1] == "shipyard_outbound_manifest"
    assert rows[0][2] == 1
    assert rows[0][3]["line_count"] == 2
    assert rows[0][3]["manifest_no"] == "MO-TEST-0007"
    assert (
        rows[0][3]["source_file_sha256"]
        == manifest["source_file_sha256"]
    )
