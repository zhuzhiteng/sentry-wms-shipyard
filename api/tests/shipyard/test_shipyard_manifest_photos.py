"""Manifest detail exposes ticket photo metadata (B13)."""

import hashlib

from db_test_context import get_raw_connection
from shipyard.helpers import (
    PNG_BYTES,
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    single_line_manifest_bytes,
    upload_manifest,
    workbook_bytes,
)


def _two_line_manifest_bytes(ship_no):
    return workbook_bytes(
        [
            ["测试船舶配件有限公司"],
            ["2026舾装件发货清单"],
            ["序号", "船号", "品名", "图号", "图名", "件数"],
            ["1", ship_no, "舾装件", "D-001", "制作图A", 15],
            ["2", ship_no, "舾装件", "D-001", "制作图B", 5],
        ]
    )


def _prepare_ship(client, headers, ship_no, drawings=("D-001",)):
    for drawing in drawings:
        create_binding(client, headers, ship_no, drawing=drawing)
    create_zone_mapping(client, headers, ship_no)


def _insert_photo(
    ticket_id,
    *,
    photo_kind,
    tag_suffix,
    file_name,
    created_at,
    uploaded_by="demo_shipyard_receiver",
):
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute(
        """
        INSERT INTO shipyard_photos
            (ticket_id, warehouse_id, tag_suffix, photo_kind, file_name,
             content_type, file_size, file_sha256, file_bytes, uploaded_by,
             created_at)
        VALUES
            (%s, 1, %s, %s, %s, 'image/png', %s, %s, %s, %s, %s)
        RETURNING photo_id
        """,
        (
            ticket_id,
            tag_suffix,
            photo_kind,
            file_name,
            len(PNG_BYTES),
            hashlib.sha256(file_name.encode()).hexdigest(),
            PNG_BYTES,
            uploaded_by,
            created_at,
        ),
    )
    photo_id = str(cursor.fetchone()[0])
    cursor.close()
    return photo_id


def _manifest_detail(client, headers, manifest_id):
    response = client.get(
        f"/api/shipyard/inbound/manifests/{manifest_id}",
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _upload_and_confirm(client, headers, content, manifest_no):
    preview = upload_manifest(client, headers, content, manifest_no=manifest_no)
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirmed = confirm_manifest(client, headers, manifest_id)
    return manifest_id, confirmed["tickets"]


def test_tickets_without_photos_expose_empty_array(client, auth_headers):
    _prepare_ship(client, auth_headers, "H9801")
    manifest_id, tickets = _upload_and_confirm(
        client,
        auth_headers,
        single_line_manifest_bytes("H9801"),
        "IN-PHOTO-9801",
    )
    assert len(tickets) == 1

    payload = _manifest_detail(client, auth_headers, manifest_id)
    assert len(payload["tickets"]) == 1
    assert payload["tickets"][0]["photos"] == []


def test_ticket_photos_are_ordered_and_metadata_only(client, auth_headers):
    _prepare_ship(client, auth_headers, "H9802")
    manifest_id, tickets = _upload_and_confirm(
        client,
        auth_headers,
        _two_line_manifest_bytes("H9802"),
        "IN-PHOTO-9802",
    )
    assert len(tickets) == 2
    ticket = next(
        item for item in tickets if item["declared_quantity"] == "15.000"
    )

    later_id = _insert_photo(
        ticket["ticket_id"],
        photo_kind="DIFFERENCE",
        tag_suffix="1-2",
        file_name="差异照片.png",
        created_at="2026-12-09T10:00:02+00:00",
    )
    earlier_id = _insert_photo(
        ticket["ticket_id"],
        photo_kind="PALLET",
        tag_suffix="1-1",
        file_name="托盘照片.png",
        created_at="2026-12-09T10:00:01+00:00",
    )

    payload = _manifest_detail(client, auth_headers, manifest_id)
    detail = next(
        item
        for item in payload["tickets"]
        if item["ticket_id"] == ticket["ticket_id"]
    )
    photos = detail["photos"]
    assert [photo["photo_id"] for photo in photos] == [earlier_id, later_id]
    assert [photo["photo_kind"] for photo in photos] == ["PALLET", "DIFFERENCE"]
    assert [photo["tag_suffix"] for photo in photos] == ["1-1", "1-2"]
    assert [photo["file_name"] for photo in photos] == [
        "托盘照片.png",
        "差异照片.png",
    ]
    for photo in photos:
        assert set(photo) == {
            "photo_id",
            "photo_kind",
            "tag_suffix",
            "file_name",
            "content_type",
            "file_size",
            "uploaded_by",
            "created_at",
        }
        assert photo["content_type"] == "image/png"
        assert photo["file_size"] == len(PNG_BYTES)
        assert photo["uploaded_by"] == "demo_shipyard_receiver"
        assert photo["created_at"].startswith("2026-12-09T10:00:0")
    assert "file_sha256" not in photos[0]
    assert "file_bytes" not in photos[0]
    assert detail["photos"][0]["created_at"] < detail["photos"][1]["created_at"]


def test_photos_are_grouped_per_ticket(client, auth_headers):
    _prepare_ship(client, auth_headers, "H9803")
    manifest_id, tickets = _upload_and_confirm(
        client,
        auth_headers,
        _two_line_manifest_bytes("H9803"),
        "IN-PHOTO-9803",
    )
    assert len(tickets) == 2
    big = next(
        item for item in tickets if item["declared_quantity"] == "15.000"
    )
    small = next(
        item for item in tickets if item["declared_quantity"] == "5.000"
    )
    big_photo = _insert_photo(
        big["ticket_id"],
        photo_kind="GROUP",
        tag_suffix=None,
        file_name="整组照片.png",
        created_at="2026-12-09T11:00:00+00:00",
    )
    small_photo = _insert_photo(
        small["ticket_id"],
        photo_kind="AREA",
        tag_suffix=None,
        file_name="区域照片.png",
        created_at="2026-12-09T11:00:01+00:00",
    )

    payload = _manifest_detail(client, auth_headers, manifest_id)
    by_ticket = {
        item["ticket_id"]: item["photos"] for item in payload["tickets"]
    }
    assert [photo["photo_id"] for photo in by_ticket[big["ticket_id"]]] == [
        big_photo
    ]
    assert [photo["photo_id"] for photo in by_ticket[small["ticket_id"]]] == [
        small_photo
    ]
    assert len(by_ticket[big["ticket_id"]]) == 1
    assert len(by_ticket[small["ticket_id"]]) == 1
    assert by_ticket[big["ticket_id"]][0]["photo_kind"] == "GROUP"
    assert by_ticket[small["ticket_id"]][0]["photo_kind"] == "AREA"
    assert by_ticket[big["ticket_id"]][0]["tag_suffix"] is None
