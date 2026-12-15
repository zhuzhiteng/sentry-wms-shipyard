"""Outbound change orders: a manual manifest derived from an existing one (B46).

D-29 keeps the change relation out of the manifest row: the child is an
independent PARSED manifest with its own number and digest, and
shipyard_outbound_manifest_changes records what it was derived from and why.
Creating a manifest without a parent must stay byte-compatible with the pre-B46
payload, and the parent row must not change at all.
"""

import os
import uuid
from pathlib import Path

import psycopg2
import pytest

from db_test_context import get_raw_connection
from shipyard.helpers import create_binding

URL = "/api/shipyard/outbound/manual-manifests"
DETAIL_URL = "/api/shipyard/outbound/formal-manifests"
MANUAL_ACTION = "SHIPYARD_OUTBOUND_MANIFEST_MANUAL"
CHANGED_ACTION = "SHIPYARD_OUTBOUND_MANIFEST_CHANGED"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "100_shipyard_outbound_manifest_changes.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _one(query, params=None):
    rows = _sql(query, params)
    assert rows, query
    return rows[0]


def _no():
    return f"MO-{uuid.uuid4().hex[:10].upper()}"


def _line(**overrides):
    line = {
        "ship_no": "H9601",
        "engineering_no": "H9601",
        "production_drawing_no": "D-001",
        "manufacturer_name": "测试船舶配件有限公司",
        "material_code": "MAT-9601",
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
        "factory_shipment_no": "CX-CHANGE-001",
        "lines": [_line()],
    }
    body.update(overrides)
    return body


def _create(client, headers, **overrides):
    return client.post(URL, json=_body(**overrides), headers=headers)


def _detail(client, headers, manifest_id):
    return client.get(f"{DETAIL_URL}/{manifest_id}", headers=headers)


def _manifest_row(manifest_id):
    return _one(
        """
        SELECT status, metadata::text, source_file_sha256, manifest_no,
               source_file_name, source_template_version, created_by,
               created_at, updated_at
          FROM shipyard_outbound_manifests
         WHERE manifest_id = %s::uuid
        """,
        (manifest_id,),
    )


def _line_count(manifest_id):
    return _one(
        """
        SELECT COUNT(*)
          FROM shipyard_outbound_manifest_lines
         WHERE manifest_id = %s::uuid
        """,
        (manifest_id,),
    )[0]


def test_migration_100_is_idempotent_and_adds_the_change_table():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        # Both runs must succeed: re-applying the migration is a no-op.
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        connection.cursor().execute(migration)
        connection.cursor().execute(migration)

        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable, character_maximum_length
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_outbound_manifest_changes'
            """
        )
        columns = {row[0]: row[1:] for row in cursor.fetchall()}
        assert set(columns) == {
            "change_id",
            "warehouse_id",
            "parent_manifest_id",
            "child_manifest_id",
            "change_reason",
            "created_by",
            "created_at",
        }
        assert columns["change_id"][:2] == ("uuid", "NO")
        assert columns["warehouse_id"][:2] == ("integer", "NO")
        assert columns["parent_manifest_id"][:2] == ("uuid", "NO")
        assert columns["child_manifest_id"][:2] == ("uuid", "NO")
        assert columns["change_reason"] == ("character varying", "NO", 500)
        assert columns["created_by"][:2] == ("character varying", "NO")
        assert columns["created_at"][:2] == ("timestamp with time zone", "NO")

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_manifest_changes'::regclass
               AND contype = 'u'
            """
        )
        unique_defs = [row[0] for row in cursor.fetchall()]
        assert any("(child_manifest_id)" in definition for definition in unique_defs)

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_manifest_changes'::regclass
               AND contype = 'c'
            """
        )
        check_defs = " ".join(row[0] for row in cursor.fetchall())
        assert "btrim" in check_defs

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_manifest_changes'::regclass
               AND contype = 'f'
            """
        )
        foreign_defs = [row[0] for row in cursor.fetchall()]
        assert len(foreign_defs) == 3
        assert sum("ON DELETE RESTRICT" in row for row in foreign_defs) == 2

        cursor.execute(
            """
            SELECT indexname
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND tablename = 'shipyard_outbound_manifest_changes'
            """
        )
        index_names = {row[0] for row in cursor.fetchall()}
        assert "ix_shipyard_outbound_manifest_change_parent" in index_names
        assert "ix_shipyard_outbound_manifest_change_warehouse" in index_names
        assert "uq_shipyard_outbound_manifest_change_child" in index_names
    finally:
        connection.close()


def test_schema_sql_mirrors_migration_100():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "-- mig 100" in schema
    assert "CREATE TABLE IF NOT EXISTS shipyard_outbound_manifest_changes" in schema
    assert "uq_shipyard_outbound_manifest_change_child" in schema
    assert "shipyard_outbound_manifest_change_reason" in schema
    assert "ix_shipyard_outbound_manifest_change_parent" in schema
    assert "ix_shipyard_outbound_manifest_change_warehouse" in schema


def test_manifest_without_parent_keeps_the_old_payload(client, auth_headers):
    manifest_no = _no()

    created = _create(client, auth_headers, manifest_no=manifest_no)

    assert created.status_code == 201, created.get_json()
    payload = created.get_json()
    # The only new key is the (empty) relation; nothing was removed.
    assert set(payload) == {"manifest", "lines", "order", "validation", "change"}
    assert payload["change"] == {"parent": None, "children": []}
    assert set(payload["manifest"]) == {
        "manifest_id",
        "warehouse_id",
        "manifest_no",
        "factory_shipment_no",
        "source_file_name",
        "source_file_sha256",
        "source_template_version",
        "status",
        "metadata",
        "created_by",
        "created_at",
        "updated_at",
    }
    assert payload["manifest"]["manifest_no"] == manifest_no
    assert payload["manifest"]["status"] == "PARSED"
    assert payload["manifest"]["source_template_version"] == "manual-v1"
    assert payload["manifest"]["metadata"] == {"source": "MANUAL"}

    detail = _detail(client, auth_headers, payload["manifest"]["manifest_id"])
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json() == payload

    # 反证: no relation row and no change audit were written.
    assert _one("SELECT COUNT(*) FROM shipyard_outbound_manifest_changes")[0] == 0
    assert (
        _one(
            "SELECT COUNT(*) FROM audit_log WHERE action_type = %s",
            (CHANGED_ACTION,),
        )[0]
        == 0
    )
    assert (
        _one(
            "SELECT COUNT(*) FROM audit_log WHERE action_type = %s",
            (MANUAL_ACTION,),
        )[0]
        >= 1
    )


def test_change_order_links_parent_and_child(client, auth_headers):
    parent_no = _no()
    parent = _create(client, auth_headers, manifest_no=parent_no).get_json()
    parent_id = parent["manifest"]["manifest_id"]
    parent_before = _manifest_row(parent_id)
    parent_lines_before = _line_count(parent_id)

    child_no = _no()
    created = _create(
        client,
        auth_headers,
        manifest_no=child_no,
        parent_manifest_id=parent_id,
        change_reason="  数量由 4.5 调整为 6  ",
    )

    assert created.status_code == 201, created.get_json()
    child = created.get_json()
    child_id = child["manifest"]["manifest_id"]
    assert child_id != parent_id
    assert child["manifest"]["status"] == "PARSED"
    assert child["manifest"]["manifest_no"] == child_no
    assert child["manifest"]["metadata"] == {"source": "MANUAL"}
    # The child is a standalone manifest: its own digest, not the parent's.
    assert (
        child["manifest"]["source_file_sha256"]
        != parent["manifest"]["source_file_sha256"]
    )
    assert child["change"] == {
        "parent": {"manifest_id": parent_id, "manifest_no": parent_no},
        "children": [],
    }

    parent_detail = _detail(client, auth_headers, parent_id)
    assert parent_detail.status_code == 200, parent_detail.get_json()
    children = parent_detail.get_json()["change"]["children"]
    assert len(children) == 1
    assert set(children[0]) == {
        "manifest_id",
        "manifest_no",
        "created_at",
        "change_reason",
    }
    assert children[0]["manifest_id"] == child_id
    assert children[0]["manifest_no"] == child_no
    assert children[0]["change_reason"] == "数量由 4.5 调整为 6"
    assert children[0]["created_at"]

    # 变更记录原文
    rows = _sql(
        """
        SELECT warehouse_id, parent_manifest_id::text, child_manifest_id::text,
               change_reason, created_by
          FROM shipyard_outbound_manifest_changes
         WHERE child_manifest_id = %s::uuid
        """,
        (child_id,),
    )
    assert len(rows) == 1
    assert rows[0][0] == 1
    assert rows[0][1] == parent_id
    assert rows[0][2] == child_id
    assert rows[0][3] == "数量由 4.5 调整为 6"
    assert rows[0][4] == child["manifest"]["created_by"]

    # 审计：手工单一条 + 变更单一条
    audits = _sql(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = %s
           AND details->>'child_manifest_id' = %s
        """,
        (CHANGED_ACTION, child_id),
    )
    assert len(audits) == 1
    details = audits[0][0]
    assert details["parent_manifest_id"] == parent_id
    assert details["parent_manifest_no"] == parent_no
    assert details["child_manifest_id"] == child_id
    assert details["child_manifest_no"] == child_no
    assert details["change_reason"] == "数量由 4.5 调整为 6"

    # 反证：父单一行未变（含 updated_at），明细行数不变。
    assert _manifest_row(parent_id) == parent_before
    assert _line_count(parent_id) == parent_lines_before


def test_change_order_accepts_a_confirmed_parent(client, auth_headers):
    ship_no = f"H{uuid.uuid4().hex[:6].upper()}"
    create_binding(client, auth_headers, ship_no)
    parent_no = _no()
    parent = _create(
        client,
        auth_headers,
        manifest_no=parent_no,
        lines=[_line(ship_no=ship_no, engineering_no=ship_no)],
    ).get_json()
    parent_id = parent["manifest"]["manifest_id"]
    confirmed = client.post(
        f"{DETAIL_URL}/{parent_id}/confirm",
        json={},
        headers=auth_headers,
    )
    assert confirmed.status_code == 200, confirmed.get_json()
    order_id = confirmed.get_json()["order"]["outbound_order_id"]
    confirmed_detail = _detail(client, auth_headers, parent_id)
    assert confirmed_detail.status_code == 200, confirmed_detail.get_json()
    assert confirmed_detail.get_json()["manifest"]["status"] == "CONFIRMED"

    child_no = _no()
    created = _create(
        client,
        auth_headers,
        manifest_no=child_no,
        parent_manifest_id=parent_id,
        change_reason="确认后追加一行",
        lines=[
            _line(ship_no=ship_no, engineering_no=ship_no),
            _line(ship_no=ship_no, engineering_no=ship_no, material_code="MAT-9602"),
        ],
    )

    assert created.status_code == 201, created.get_json()
    child = created.get_json()
    assert child["change"]["parent"] == {
        "manifest_id": parent_id,
        "manifest_no": parent_no,
    }
    assert len(child["lines"]) == 2

    parent_after = _detail(client, auth_headers, parent_id).get_json()
    assert parent_after["manifest"]["status"] == "CONFIRMED"
    assert parent_after["order"]["outbound_order_id"] == order_id
    assert [row["manifest_no"] for row in parent_after["change"]["children"]] == [
        child_no
    ]


def test_change_order_rejects_a_void_parent(client, auth_headers):
    parent = _create(client, auth_headers, manifest_no=_no()).get_json()
    parent_id = parent["manifest"]["manifest_id"]
    voided = client.post(
        f"{DETAIL_URL}/{parent_id}/void",
        json={"reason": "客户取消"},
        headers=auth_headers,
    )
    assert voided.status_code == 200, voided.get_json()
    assert voided.get_json()["manifest"]["status"] == "VOID"

    child_no = _no()
    created = _create(
        client,
        auth_headers,
        manifest_no=child_no,
        parent_manifest_id=parent_id,
        change_reason="作废后仍想派生",
    )

    assert created.status_code == 409, created.get_json()
    body = created.get_json()
    assert body["error"] == "outbound_manifest_state_conflict"
    assert body["status"] == "VOID"
    # 单事务：没有留下子单，也没有留下变更记录。
    assert (
        _one(
            "SELECT COUNT(*) FROM shipyard_outbound_manifests WHERE manifest_no = %s",
            (child_no,),
        )[0]
        == 0
    )
    assert (
        _one(
            "SELECT COUNT(*) FROM shipyard_outbound_manifest_changes "
            " WHERE parent_manifest_id = %s::uuid",
            (parent_id,),
        )[0]
        == 0
    )


def test_change_order_rejects_a_missing_parent(client, auth_headers):
    created = _create(
        client,
        auth_headers,
        manifest_no=_no(),
        parent_manifest_id=str(uuid.uuid4()),
        change_reason="父单不存在",
    )

    assert created.status_code == 404, created.get_json()
    assert created.get_json()["error"] == "outbound_manifest_not_found"


def test_change_order_rejects_a_parent_from_another_warehouse(client, auth_headers):
    code = f"W{uuid.uuid4().hex[:8].upper()}"
    warehouse_id = _one(
        "INSERT INTO warehouses (warehouse_code, warehouse_name) "
        " VALUES (%s, %s) RETURNING warehouse_id",
        (code, code),
    )[0]
    foreign_parent_no = _no()
    foreign_parent = _create(
        client,
        auth_headers,
        warehouse_id=warehouse_id,
        manifest_no=foreign_parent_no,
    )
    assert foreign_parent.status_code == 201, foreign_parent.get_json()
    foreign_parent_id = foreign_parent.get_json()["manifest"]["manifest_id"]

    child_no = _no()
    created = _create(
        client,
        auth_headers,
        manifest_no=child_no,
        parent_manifest_id=foreign_parent_id,
        change_reason="跨仓父单",
    )

    assert created.status_code == 404, created.get_json()
    assert created.get_json()["error"] == "outbound_manifest_not_found"
    assert (
        _one(
            "SELECT COUNT(*) FROM shipyard_outbound_manifests WHERE manifest_no = %s",
            (child_no,),
        )[0]
        == 0
    )


def test_change_reason_without_parent_is_rejected(client, auth_headers):
    manifest_no = _no()

    created = _create(
        client,
        auth_headers,
        manifest_no=manifest_no,
        change_reason="只给了原因",
    )

    assert created.status_code == 400, created.get_json()
    assert created.get_json()["error"] == "change_reason_requires_parent_manifest"
    assert (
        _one(
            "SELECT COUNT(*) FROM shipyard_outbound_manifests WHERE manifest_no = %s",
            (manifest_no,),
        )[0]
        == 0
    )
    assert _one("SELECT COUNT(*) FROM shipyard_outbound_manifest_changes")[0] == 0


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_parent_without_change_reason_is_rejected(client, auth_headers, reason):
    parent = _create(client, auth_headers, manifest_no=_no()).get_json()
    parent_id = parent["manifest"]["manifest_id"]
    payload = _body(
        manifest_no=_no(),
        parent_manifest_id=parent_id,
    )
    if reason is not None:
        payload["change_reason"] = reason

    created = client.post(URL, json=payload, headers=auth_headers)

    assert created.status_code == 400, created.get_json()
    assert created.get_json()["error"] == "change_reason_required"
    assert (
        _one(
            "SELECT COUNT(*) FROM shipyard_outbound_manifest_changes "
            " WHERE parent_manifest_id = %s::uuid",
            (parent_id,),
        )[0]
        == 0
    )


def test_child_manifest_no_conflict_is_still_409(client, auth_headers):
    existing_no = _no()
    _create(client, auth_headers, manifest_no=existing_no)
    parent = _create(client, auth_headers, manifest_no=_no()).get_json()
    parent_id = parent["manifest"]["manifest_id"]

    created = _create(
        client,
        auth_headers,
        manifest_no=existing_no,
        parent_manifest_id=parent_id,
        change_reason="单号撞车",
    )

    assert created.status_code == 409, created.get_json()
    body = created.get_json()
    assert body["error"] == "outbound_manifest_no_conflict"
    assert (
        _one(
            "SELECT COUNT(*) FROM shipyard_outbound_manifest_changes "
            " WHERE parent_manifest_id = %s::uuid",
            (parent_id,),
        )[0]
        == 0
    )


def test_manifest_list_exposes_the_relation(client, auth_headers):
    parent_no = _no()
    parent = _create(client, auth_headers, manifest_no=parent_no).get_json()
    child_no = _no()
    _create(
        client,
        auth_headers,
        manifest_no=child_no,
        parent_manifest_id=parent["manifest"]["manifest_id"],
        change_reason="列表关系",
    )

    listing = client.get(f"{DETAIL_URL}?warehouse_id=1&limit=200", headers=auth_headers)

    assert listing.status_code == 200, listing.get_json()
    items = {
        item["manifest_no"]: item for item in listing.get_json()["manifests"]
    }
    assert items[parent_no]["parent_manifest_no"] is None
    assert items[parent_no]["child_count"] == 1
    assert items[child_no]["parent_manifest_no"] == parent_no
    assert items[child_no]["child_count"] == 0
    # Existing keys stay; the relation is additive.
    assert {
        "manifest_id",
        "manifest_no",
        "factory_shipment_no",
        "source_file_name",
        "status",
        "line_count",
        "total_quantity",
        "outbound_order_id",
        "outbound_order_no",
        "outbound_order_status",
        "created_by",
        "created_at",
        "parent_manifest_no",
        "child_count",
    } <= set(items[child_no])
