#!/usr/bin/env python3
"""船厂出库端到端冒烟脚本（B58）。

一条命令验完 51/53/54 三条链路，不需要点 UI，也不需要 OCR 凭据：

* A 装车闸门（B51/B52）：LOADED 单上的 OUTBOUND 任务撤销出库必须 409，
  且票状态、库存、流水条数一条都不许动；
* B 退回入库（B53/B54）：同一张 LOADED 单退回一张票，票回 IN_STOCK、
  任务 RETURNED、托盘 STORED、单据仍是 LOADED、流水多一条 RETURN；
  重复退回必须 409 outbound_return_exists；
* C 回库后再出库（B54）：给同一张票建手工出库单、确认分配、
  全托异常放行核销、装车确认，票重新 OUTBOUND；
* D 撤销链（B26/B41）：撤装车 → 撤销出库 → 回库，票回 IN_STOCK、托盘 STORED。

默认 `--dry-run`：只读，打印将要调用的接口与目标单据；加 `--apply` 才写。
核销走「全托异常放行」（D-31），所以不调用 OCR，也不需要任何 OCR 凭据。

只用标准库：urllib / json / argparse / subprocess。数据库断言通过
`docker exec <容器> psql` 执行只读 SQL；容器不可用时加 `--no-db` 退化为
纯接口断言（脚本会打印 SKIP）。

用法::

    python tools/e2e_shipyard_smoke.py                    # 只读预览
    python tools/e2e_shipyard_smoke.py --apply            # 真正跑四条链
    python tools/e2e_shipyard_smoke.py --apply --ticket-id <uuid>

`--apply` 默认只允许指向本机回环（127.0.0.1 / localhost / ::1），
写远端环境必须显式加 `--allow-remote`。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

# Windows 控制台/重定向默认可能是 GBK；先把 stdout 固定成 UTF-8，
# 这样 --help 与正文里的中文不会被拆成乱码。
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (OSError, ValueError):
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except (OSError, ValueError):
        pass

# tests/shipyard/helpers.py 里的 1x1 PNG：服务端只嗅探 PNG magic + IHDR，
# 不需要真实像素数据，所以这里照抄同一份字节，保证上传一定被接受。
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR"
    b"\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
)

PHOTO_KINDS = ("PALLET", "AREA", "EXCEPTION")

COUNT_TABLES = (
    "shipyard_cargo_tickets",
    "shipyard_outbound_orders",
    "shipyard_outbound_tasks",
    "shipyard_outbound_returns",
    "shipyard_outbound_reversals",
    "shipyard_outbound_loading_confirmations",
    "shipyard_outbound_manifests",
    "shipyard_outbound_manifest_lines",
    "shipyard_outbound_order_lines",
    "shipyard_outbound_confirmations",
    "shipyard_outbound_confirmation_pallets",
    "shipyard_outbound_exception_pallets",
    "shipyard_stock_ledger",
    "shipyard_pallet_units",
    "shipyard_photos",
)

# 任务书 2026-12-12 修订：脚本不得回滚整库（不 pg_restore / 不 DROP /
# 不终止连接）。收尾只打印本次新增/改动的行数与 id，复原由负责人按 id 人工决定。


class SmokeError(RuntimeError):
    """一条断言无法继续时的硬错误。"""


# --- HTTP -----------------------------------------------------------------


class Response:
    def __init__(self, status: int, data, text: str, elapsed: float):
        self.status = status
        self.data = data
        self.text = text
        self.elapsed = elapsed

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def code(self):
        if isinstance(self.data, dict):
            return self.data.get("error")
        return None

    def summary(self, limit: int = 300) -> str:
        if isinstance(self.data, dict):
            return json.dumps(self.data, ensure_ascii=False)[:limit]
        return self.text[:limit]


class Api:
    def __init__(self, base_url: str, timeout: float, retries: int = 1):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = max(retries, 0)
        self.token: str | None = None

    def login(self, username: str, password: str) -> dict:
        response = self.call(
            "POST",
            "/api/auth/login",
            json_body={"username": username, "password": password},
        )
        if not response.ok or not isinstance(response.data, dict):
            raise SmokeError(
                f"登录失败：HTTP {response.status} {response.summary()}"
            )
        token = response.data.get("token") or response.data.get("access_token")
        if not token:
            raise SmokeError(f"登录响应没有 token：{response.summary()}")
        self.token = token
        return response.data.get("user") or {}

    def call(
        self,
        method: str,
        path: str,
        *,
        json_body=None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> Response:
        url = self.base_url + path
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            content_type = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(
            url, data=body, headers=headers, method=method
        )
        started = time.perf_counter()
        attempt = 0
        while True:
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as raw:
                    payload = raw.read()
                    elapsed = time.perf_counter() - started
                    return self._wrap(raw.status, payload, elapsed)
            except urllib.error.HTTPError as exc:  # 4xx/5xx 也要拿到 body
                payload = exc.read()
                elapsed = time.perf_counter() - started
                # 502/503 是网关层失败（dev 的 docker 代理偶发），请求大概率
                # 没进应用；GET 与带幂等的写都可以安全重试一次。
                if exc.code in (502, 503) and attempt < self.retries:
                    attempt += 1
                    print(f"  RETRY {method} {path}（HTTP {exc.code}）")
                    time.sleep(0.5)
                    continue
                return self._wrap(exc.code, payload, elapsed)
            except urllib.error.URLError as exc:
                if method == "GET" and attempt < self.retries:
                    attempt += 1
                    print(f"  RETRY {method} {path}（{exc.reason}）")
                    time.sleep(0.5)
                    continue
                raise SmokeError(
                    f"{method} {path} 连不上 {self.base_url}：{exc.reason}"
                )
            except TimeoutError:
                raise SmokeError(f"{method} {path} 超时（{self.timeout}s）")

    @staticmethod
    def _wrap(status: int, payload: bytes, elapsed: float) -> Response:
        text = payload.decode("utf-8", errors="replace")
        try:
            data = json.loads(text) if text else None
        except json.JSONDecodeError:
            data = None
        return Response(status, data, text, elapsed)

    def get(self, path: str) -> Response:
        return self.call("GET", path)

    def post(self, path: str, body: dict | None = None) -> Response:
        return self.call("POST", path, json_body=body if body is not None else {})

    def post_photo(self, path: str, fields: dict[str, str], filename: str) -> Response:
        body, content_type = _multipart(fields, filename, PNG_BYTES)
        return self.call("POST", path, body=body, content_type=content_type)


def _multipart(fields: dict[str, str], filename: str, content: bytes):
    boundary = "----e2e-smoke-" + secrets.token_hex(8)
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"'.encode())
        chunks.append(b"")
        chunks.append(str(value).encode("utf-8"))
    chunks.append(f"--{boundary}".encode())
    chunks.append(
        (
            f'Content-Disposition: form-data; name="file"; filename="{filename}"'
        ).encode()
    )
    chunks.append(b"Content-Type: image/png")
    chunks.append(b"")
    chunks.append(content)
    chunks.append(f"--{boundary}--".encode())
    chunks.append(b"")
    return b"\r\n".join(chunks), f"multipart/form-data; boundary={boundary}"


# --- 数据库（只读断言） ----------------------------------------------------


class Db:
    def __init__(self, container: str, url: str | None):
        self.container = container
        self.url = url
        self.available = bool(self.url and shutil.which("docker"))
        self.reason = ""
        if not shutil.which("docker"):
            self.reason = "宿主机没有 docker"
        elif not url:
            self.reason = f"容器 {container} 没有 DATABASE_URL"

    @classmethod
    def discover(cls, container: str) -> "Db":
        url = None
        if shutil.which("docker"):
            try:
                proc = subprocess.run(
                    ["docker", "exec", container, "printenv", "DATABASE_URL"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if proc.returncode == 0:
                    url = proc.stdout.strip() or None
            except (OSError, subprocess.SubprocessError):
                url = None
        return cls(container, url)

    def query(self, sql: str) -> list[list[str]]:
        if not self.available:
            raise SmokeError(f"数据库不可用：{self.reason}")
        try:
            proc = subprocess.run(
                [
                    "docker",
                    "exec",
                    self.container,
                    "psql",
                    self.url,
                    "-t",
                    "-A",
                    "-F",
                    "\t",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    sql,
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SmokeError(f"psql 调用失败：{exc}")
        if proc.returncode != 0:
            raise SmokeError(f"SQL 失败：{proc.stderr.strip()[:300]}")
        rows = []
        for line in proc.stdout.splitlines():
            if line == "":
                continue
            rows.append(line.split("\t"))
        return rows

    def scalar(self, sql: str) -> str | None:
        rows = self.query(sql)
        return rows[0][0] if rows else None

    def counts(self) -> dict[str, int]:
        union = " UNION ALL ".join(
            f"SELECT '{table}', count(*) FROM {table}" for table in COUNT_TABLES
        )
        return {
            name: int(count)
            for name, count in self.query(union)
        }

    def ledger(self, ticket_id: str) -> list[tuple[str, str, str]]:
        return [
            (row[0], row[1], row[2])
            for row in self.query(
                "SELECT source_type, quantity_delta, balance_after "
                "FROM shipyard_stock_ledger "
                f"WHERE ticket_id = '{ticket_id}'::uuid ORDER BY ledger_id"
            )
        ]


# --- 输出与断言 -----------------------------------------------------------


class Reporter:
    def __init__(self) -> None:
        self.checks = 0
        self.failures: list[str] = []
        self.skips = 0
        self._last = time.perf_counter()

    def section(self, title: str) -> None:
        self._last = time.perf_counter()
        print(f"\n[{title}]")

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        self.checks += 1
        elapsed = time.perf_counter() - self._last
        self._last = time.perf_counter()
        suffix = f"：{detail}" if detail else ""
        timing = f"（{elapsed:.2f}s）"
        if ok:
            print(f"  PASS {label}{suffix}{timing}")
        else:
            self.failures.append(label)
            print(f"  FAIL {label}{suffix}{timing}")
        return ok

    def equal(self, label: str, actual, expected) -> bool:
        return self.check(label, actual == expected, f"{actual!r} != {expected!r}"
                          if actual != expected else f"{actual!r}")

    def skip(self, label: str, detail: str = "") -> None:
        self.skips += 1
        suffix = f"：{detail}" if detail else ""
        print(f"  SKIP {label}{suffix}")

    def plan(self, method: str, path: str, note: str = "") -> None:
        suffix = f"  # {note}" if note else ""
        print(f"  PLAN {method} {path}{suffix}")


# --- 工具 -----------------------------------------------------------------


def _key(prefix: str) -> str:
    return f"e2e-{prefix}-{int(time.time() * 1000)}-{secrets.token_hex(4)}"


def _dec(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


def _q(value) -> str:
    """把 uuid 字符串塞进 SQL 字面量。只用于脚本自己拿到的 uuid。"""
    return "'" + str(value).replace("'", "''") + "'"


def _ticket_path(ticket_id: str, warehouse_id: int) -> str:
    return (
        f"/api/shipyard/inventory/tickets/{ticket_id}"
        f"?warehouse_id={warehouse_id}"
    )


def _order_path(order_id: str) -> str:
    return f"/api/shipyard/outbound/orders/{order_id}"


# --- 冒烟流程 -------------------------------------------------------------


class Smoke:
    def __init__(self, args, reporter: Reporter, db: Db) -> None:
        self.args = args
        self.apply = args.apply
        self.warehouse_id = args.warehouse_id
        self.api = Api(args.base_url, args.timeout, args.retries)
        self.db = db
        self.reporter = reporter
        self.affected: list[str] = []
        self.ids: dict[str, list[tuple[str, str]]] = {
            "manifest": [],
            "order": [],
            "task": [],
            "ticket": [],
            "return": [],
            "reversal": [],
        }
        self.ledger_max_before: int | None = None
        self.ticket_id: str | None = None
        self.ticket_no: str | None = None
        self.ticket: dict = {}
        self.no_db_notes: list[str] = []

    # -- 发现目标 ---------------------------------------------------------
    def discover(self) -> None:
        reporter = self.reporter
        reporter.section("0 目标单据")
        user = self.api.login(self.args.username, self.args.password)
        reporter.check(
            "登录成功",
            bool(user),
            f"{user.get('username')} / {user.get('role')}",
        )
        orders = self.api.get(
            f"/api/shipyard/outbound/orders"
            f"?warehouse_id={self.warehouse_id}&limit=100"
        )
        if not orders.ok:
            raise SmokeError(f"取不到出库单：{orders.status} {orders.summary()}")
        loaded = [
            order
            for order in orders.data.get("orders", [])
            if order.get("status") == "LOADED"
        ]
        reporter.check(
            "找到 LOADED 出库单",
            bool(loaded),
            f"{len(loaded)} 张",
        )

        candidates = []
        for order in sorted(loaded, key=lambda row: row["created_at"], reverse=True):
            detail = self.api.get(_order_path(order["outbound_order_id"]))
            if not detail.ok:
                continue
            for task in detail.data.get("tasks", []):
                candidates.append((order, detail.data, task))

        if self.args.ticket_id:
            self.ticket_id = self.args.ticket_id
            self._load_ticket()
            if self.ticket.get("status") == "IN_STOCK":
                reporter.skip(
                    "A/B 装车闸门与退回入库",
                    "该票已 IN_STOCK，按任务书直接跑 C",
                )
                return
            match = next(
                (
                    item
                    for item in candidates
                    if item[2].get("ticket_id") == self.ticket_id
                    and item[2].get("status") == "OUTBOUND"
                ),
                None,
            )
            if match is None:
                raise SmokeError(
                    f"票 {self.ticket_no} 既不是 IN_STOCK，"
                    "也不在任何 LOADED 单上挂着 OUTBOUND 任务；"
                    "换一张票或先确认单据状态。"
                )
            self._select_returnable(match)
            return

        returned_candidate = next(
            (item for item in candidates if item[2].get("status") == "RETURNED"),
            None,
        )
        if returned_candidate is not None:
            order, _detail, task = returned_candidate
            self.ticket_id = task["ticket_id"]
            self._load_ticket()
            reporter.check(
                "识别到已回库的票（上次运行留下）",
                self.ticket.get("status") == "IN_STOCK",
                f"{self.ticket_no} status={self.ticket.get('status')}",
            )
            reporter.skip(
                "A/B 装车闸门与退回入库",
                "票已 IN_STOCK，直接跑 C（任务书「可重复运行」）",
            )
            reporter.plan(
                "GET",
                _order_path(order["outbound_order_id"]),
                f"上次退回来源 {order['outbound_order_no']}",
            )
            return

        returnable_candidate = next(
            (
                item
                for item in candidates
                if item[2].get("status") == "OUTBOUND" and item[2].get("pallets")
            ),
            None,
        )
        if returnable_candidate is None:
            raise SmokeError(
                "没有可退回的票：既没有「LOADED 单 + OUTBOUND 任务」，"
                "也没有上次退回留下的 RETURNED 任务。\n"
                "请确认 dev 库已按 STATUS.md 灌好演示数据，"
                "或用 --ticket-id 指定一张 IN_STOCK 的票。"
            )
        self._select_returnable(returnable_candidate)

    def _select_returnable(self, candidate) -> None:
        reporter = self.reporter
        order, detail, task = candidate
        self.ticket_id = task["ticket_id"]
        self.returnable = (order, detail, task)
        self._load_ticket()
        reporter.check(
            "选中待退回票",
            self.ticket.get("status") == "OUTBOUND",
            f"{self.ticket_no} status={self.ticket.get('status')} "
            f"on_hand={self.ticket.get('on_hand_quantity')}",
        )
        print(
            f"  目标：单 {order['outbound_order_no']}（LOADED）"
            f" / 任务 {task['task_no']}（OUTBOUND）"
            f" / 票 {task['ticket_no']}"
        )

    def _load_ticket(self) -> None:
        response = self.api.get(
            _ticket_path(self.ticket_id, self.warehouse_id)
        )
        if not response.ok or not isinstance(response.data, dict):
            raise SmokeError(
                f"取不到票 {self.ticket_id}：{response.status} {response.summary()}"
            )
        self.ticket = response.data
        self.ticket_no = self.ticket.get("ticket_no")

    def _reload_ticket(self) -> dict:
        self._load_ticket()
        return self.ticket

    def _binding_for(self, ship_no: str) -> dict | None:
        """船号 → 当前有效的绑定；多条或没有时返回 None 由票面兜底。"""
        query = urllib.parse.urlencode(
            {"ship_no": ship_no, "active_only": "true"}
        )
        response = self.api.get(f"/api/shipyard/bindings?{query}")
        if not response.ok or not isinstance(response.data, dict):
            return None
        rows = [
            row
            for row in response.data.get("bindings", [])
            if row.get("status") == "ACTIVE"
        ]
        return rows[0] if len(rows) == 1 else None

    # -- A 装车闸门 -------------------------------------------------------
    def stage_a(self) -> None:
        reporter = self.reporter
        if not hasattr(self, "returnable"):
            reporter.section("A 装车闸门（B51/B52）")
            reporter.skip("A 装车闸门", "本轮没有可退回的 LOADED 单")
            return
        order, _detail, task = self.returnable
        reporter.section("A 装车闸门（B51/B52）")
        print(
            f"  目标：单 {order['outbound_order_no']}（LOADED）"
            f" / 任务 {task['task_no']}"
        )
        before_ticket = self._reload_ticket()
        before_ledger = self._ledger_count(self.ticket_id)
        before_status = before_ticket.get("status")
        before_on_hand = _dec(before_ticket.get("on_hand_quantity"))

        path = f"/api/shipyard/outbound/tasks/{task['task_id']}/reverse"
        body = {"reason": "B58 冒烟：装车后撤销出库应被闸门拒绝"}
        if not self.apply:
            reporter.plan("POST", path, "期望 409 outbound_order_loaded")
            reporter.skip("A 撤销出库", "dry-run 不写")
            return

        response = self.api.post(path, body)
        reporter.check(
            "撤销出库被装车闸门拒绝（409 outbound_order_loaded）",
            response.status == 409
            and response.code == "outbound_order_loaded",
            f"HTTP {response.status} {response.summary()}",
        )

        after_ticket = self._reload_ticket()
        after_ledger = self._ledger_count(self.ticket_id)
        reporter.check(
            "票状态未变",
            after_ticket.get("status") == before_status,
            f"{before_status} → {after_ticket.get('status')}",
        )
        reporter.check(
            "库存未变",
            _dec(after_ticket.get("on_hand_quantity")) == before_on_hand,
            f"{before_on_hand} → {after_ticket.get('on_hand_quantity')}",
        )
        if self.db.available:
            reporter.check(
                "流水条数未变",
                after_ledger == before_ledger,
                f"{before_ledger} → {after_ledger}",
            )
        else:
            reporter.skip("流水条数未变", f"无数据库：{self.db.reason}")
        self._check(
            "未生成撤销记录",
            "SELECT count(*) FROM shipyard_outbound_reversals "
            f"WHERE task_id = {_q(task['task_id'])}",
            "0",
        )

    def _ledger_count(self, ticket_id: str) -> int | None:
        if not self.db.available:
            return None
        return len(self.db.ledger(ticket_id))

    def _check(self, label: str, sql: str, expected: str | None = None) -> None:
        """执行一条只读 SQL 并断言；没有数据库时记 SKIP。"""
        if not self.db.available:
            self.reporter.skip(label, f"无数据库：{self.db.reason}")
            return
        actual = self.db.scalar(sql)
        ok = actual is not None if expected is None else actual == expected
        detail = (
            str(actual)
            if ok
            else f"{actual!r} != {expected!r}"
        )
        self.reporter.check(label, ok, detail)

    # -- B 退回入库 -------------------------------------------------------
    def stage_b(self) -> None:
        reporter = self.reporter
        if not hasattr(self, "returnable"):
            reporter.section("B 退回入库（B53/B54）")
            reporter.skip("B 退回入库", "本轮没有可退回的 LOADED 单")
            return
        order, _detail, task = self.returnable
        reporter.section("B 退回入库（B53/B54）")
        before = self._reload_ticket()
        before_on_hand = _dec(before.get("on_hand_quantity"))
        before_ledger = self._ledger_count(self.ticket_id)
        path = f"/api/shipyard/outbound/orders/{order['outbound_order_id']}/returns"
        body = {
            "ticket_id": self.ticket_id,
            "reason": "B58 冒烟：装车后发现错发，整票退回入库",
            "idempotency_key": _key("return"),
            "client_device_id": "E2E-SMOKE",
        }
        if not self.apply:
            reporter.plan("POST", path, f"退回票 {self.ticket_no}")
            reporter.skip(
                "B 退回入库",
                "dry-run 不写（后续 C/D 需要在 --apply 下才有意义）",
            )
            return

        response = self.api.post(path, body)
        if not reporter.check(
            "退回入库 200",
            response.ok,
            f"HTTP {response.status} {response.summary()}",
        ):
            return
        returned = response.data.get("return", {})
        quantity = _dec(returned.get("quantity"))
        reporter.check(
            "退回数量 > 0",
            quantity is not None and quantity > 0,
            f"{returned.get('quantity')}",
        )
        after = self._reload_ticket()
        reporter.equal("票状态 IN_STOCK", after.get("status"), "IN_STOCK")
        reporter.check(
            "库存回到出库前数量",
            _dec(after.get("on_hand_quantity")) == before_on_hand + quantity,
            f"{before_on_hand} + {quantity} = "
            f"{after.get('on_hand_quantity')}",
        )
        if self.db.available:
            reporter.check(
                "流水多一条 RETURN",
                self._ledger_count(self.ticket_id) == before_ledger + 1,
                f"{before_ledger} → {self._ledger_count(self.ticket_id)}",
            )
            last = self.db.ledger(self.ticket_id)[-1]
            reporter.equal("最后一条流水是 RETURN", last[0], "RETURN")
            reporter.check(
                "流水余额等于票面库存",
                _dec(last[2]) == _dec(after.get("on_hand_quantity")),
                f"{last[2]} vs {after.get('on_hand_quantity')}",
            )
        else:
            reporter.skip("流水多一条 RETURN", f"无数据库：{self.db.reason}")

        self._check(
            "任务变为 RETURNED",
            "SELECT status FROM shipyard_outbound_tasks "
            f"WHERE task_id = {_q(task['task_id'])}",
            "RETURNED",
        )
        self._check(
            "该票托盘全部 STORED",
            "SELECT count(*) FROM shipyard_pallet_units "
            f"WHERE ticket_id = {_q(self.ticket_id)} AND status <> 'STORED'",
            "0",
        )
        self._check(
            "出库单仍是 LOADED",
            "SELECT status FROM shipyard_outbound_orders "
            f"WHERE outbound_order_id = {_q(order['outbound_order_id'])}",
            "LOADED",
        )
        self._check(
            "装车确认仍在（未作废）",
            "SELECT count(*) FROM shipyard_outbound_loading_confirmations "
            f"WHERE outbound_order_id = {_q(order['outbound_order_id'])} "
            "AND voided_at IS NULL",
            "1",
        )

        repeat = dict(body)
        repeat["idempotency_key"] = _key("return-again")
        again = self.api.post(path, repeat)
        reporter.check(
            "重复退回 409 outbound_return_exists",
            again.status == 409 and again.code == "outbound_return_exists",
            f"HTTP {again.status} {again.summary()}",
        )
        self.affected.append(
            f"退回 {self.ticket_no}（{returned.get('quantity')}）"
            f" 来自单 {order['outbound_order_no']}"
        )
        self.ids["return"].append(
            (str(returned.get("return_id")), f"{self.ticket_no} 退回")
        )
        self.ids["task"].append(
            (str(task["task_id"]), f"{task['task_no']} → RETURNED")
        )
        self.ids["ticket"].append((str(self.ticket_id), str(self.ticket_no)))

    # -- C 回库后再出库 ---------------------------------------------------
    def stage_c(self) -> None:
        reporter = self.reporter
        reporter.section("C 回库后再出库（B54）")
        ticket = self._reload_ticket()
        if ticket.get("status") != "IN_STOCK":
            if not self.apply and getattr(self, "returnable", None):
                # dry-run 里 B 只打印计划，票当然还在 OUTBOUND；
                # 这不是失败，如实说明依赖关系即可。
                reporter.plan(
                    "POST",
                    "/api/shipyard/outbound/manual-manifests",
                    f"B 退回后为 {self.ticket_no} 建手工出库单",
                )
                reporter.skip(
                    "C 再出库",
                    "dry-run：先由 B 退回入库，票才会 IN_STOCK",
                )
                return
            reporter.check(
                "票可再次出库",
                False,
                f"{self.ticket_no} status={ticket.get('status')}，"
                "需要 --ticket-id 指定一张 IN_STOCK 的票",
            )
            return
        on_hand = _dec(ticket.get("on_hand_quantity"))
        reporter.check(
            "票在库且有可出库数量",
            on_hand is not None and on_hand > 0,
            f"on_hand={ticket.get('on_hand_quantity')} "
            f"托盘={ticket.get('pallet_count')}",
        )
        suffixes = list(ticket.get("tag_suffixes") or [])
        reporter.check(
            "票有托盘标签号",
            bool(suffixes),
            ",".join(suffixes),
        )
        # 出库清单的工程号/制作图必须与「船号绑定」一致，否则确认时会 422
        # binding_configuration_required；绑定值为空时才退回票面字段。
        ship_no = ticket.get("ship_no") or "SMOKE-SHIP"
        binding = self._binding_for(ship_no)
        if binding:
            print(
                f"  绑定：{ship_no} → 工程号 {binding.get('engineering_no')}"
                f" / 制作图 {binding.get('production_drawing_no')}"
            )
        factory_no = f"CX-SMOKE-{secrets.token_hex(4).upper()}"
        manifest_body = {
            "warehouse_id": self.warehouse_id,
            "factory_shipment_no": factory_no,
            "lines": [
                {
                    "ship_no": ship_no,
                    "engineering_no": (
                        (binding or {}).get("engineering_no")
                        or ticket.get("engineering_no")
                        or None
                    ),
                    "production_drawing_no": (
                        (binding or {}).get("production_drawing_no")
                        or ticket.get("production_drawing_no")
                        or "D-SMOKE"
                    ),
                    "manufacturer_name": (
                        (binding or {}).get("manufacturer_name")
                        or ticket.get("manufacturer_name")
                        or None
                    ),
                    "material_code": ticket.get("material_code"),
                    "item_name": ticket.get("item_name"),
                    "item_spec": ticket.get("item_spec") or None,
                    "demand_quantity": str(on_hand),
                    "expected_pallet_count": ticket.get("pallet_count") or None,
                }
            ],
        }
        if not self.apply:
            reporter.plan(
                "POST",
                "/api/shipyard/outbound/manual-manifests",
                f"为 {self.ticket_no} 建手工出库单（{factory_no}）",
            )
            reporter.plan(
                "POST",
                "/api/shipyard/outbound/formal-manifests/<id>/confirm",
                "期望生成 1 个 PENDING 任务",
            )
            reporter.plan(
                "POST",
                "/api/shipyard/outbound/tasks/<id>/exception-photos",
                f"{len(suffixes)} 托 × 3 张（PALLET/AREA/EXCEPTION）",
            )
            reporter.plan(
                "POST",
                "/api/shipyard/outbound/tasks/<id>/confirm",
                "全托异常放行核销",
            )
            reporter.plan(
                "POST",
                "/api/shipyard/outbound/orders/<id>/loading",
                "装车确认",
            )
            reporter.skip("C 再出库", "dry-run 不写")
            return

        created = self.api.post("/api/shipyard/outbound/manual-manifests", manifest_body)
        if not reporter.check(
            "手工出库单创建 201",
            created.status == 201,
            f"HTTP {created.status} {created.summary()}",
        ):
            return
        manifest = created.data.get("manifest", {})
        manifest_id = manifest.get("manifest_id")
        reporter.check("拿到清单号", bool(manifest.get("manifest_no")),
                       str(manifest.get("manifest_no")))
        self.ids["manifest"].append(
            (str(manifest_id), str(manifest.get("manifest_no")))
        )

        confirmed = self.api.post(
            f"/api/shipyard/outbound/formal-manifests/{manifest_id}/confirm", {}
        )
        if not reporter.check(
            "清单确认 200",
            confirmed.ok,
            f"HTTP {confirmed.status} {confirmed.summary()}",
        ):
            return
        order = confirmed.data.get("order", {})
        self.c_order_id = order.get("outbound_order_id")
        order_no = order.get("outbound_order_no")
        tasks = [
            task
            for task in confirmed.data.get("tasks", [])
            if task.get("ticket_id") == self.ticket_id
        ]
        if not reporter.check(
            "新订单下生成该票的任务",
            bool(tasks),
            f"{len(tasks)} 个",
        ):
            return
        task = tasks[0]
        reporter.equal("任务状态 PENDING", task.get("status"), "PENDING")
        self.c_task_id = task["task_id"]
        lines = confirmed.data.get("lines", [])
        reporter.check(
            "该票不在 SHORTAGE",
            all(
                line.get("status") != "SHORTAGE"
                for line in lines
                if line.get("material_code") == ticket.get("material_code")
            ),
            ",".join(
                f"{line.get('material_code')}={line.get('status')}"
                for line in lines
            ),
        )

        expected = list(task.get("expected_tag_suffixes") or suffixes)
        exceptions = []
        for suffix in expected:
            photo_ids = {}
            for kind in PHOTO_KINDS:
                upload = self.api.post_photo(
                    f"/api/shipyard/outbound/tasks/{task['task_id']}/exception-photos",
                    {"photo_kind": kind, "tag_suffix": suffix},
                    f"smoke-{kind.lower()}-{suffix}.png",
                )
                if not reporter.check(
                    f"上传 {kind} 照片（{suffix}）",
                    upload.status == 201,
                    f"HTTP {upload.status} {upload.summary()}",
                ):
                    return
                photo_ids[kind] = upload.data["photo"]["photo_id"]
            exceptions.append(
                {
                    "tag_suffix": suffix,
                    "reason": "B58 冒烟：吊牌损坏，按 D-31 全托异常放行",
                    "physical_photo_id": photo_ids["PALLET"],
                    "area_photo_id": photo_ids["AREA"],
                    "note_photo_id": photo_ids["EXCEPTION"],
                }
            )

        before_ledger = self._ledger_count(self.ticket_id)
        turnover = self.api.post(
            f"/api/shipyard/outbound/tasks/{task['task_id']}/confirm",
            {
                "idempotency_key": _key("turnover"),
                "client_device_id": "E2E-SMOKE",
                "pallets": [],
                "exceptions": exceptions,
            },
        )
        if not reporter.check(
            "全托异常放行核销 200",
            turnover.ok,
            f"HTTP {turnover.status} {turnover.summary()}",
        ):
            return
        shipped = self._reload_ticket()
        reporter.equal("票回到 OUTBOUND", shipped.get("status"), "OUTBOUND")
        reporter.check(
            "库存清零",
            _dec(shipped.get("on_hand_quantity")) == Decimal("0"),
            f"on_hand={shipped.get('on_hand_quantity')}",
        )
        if self.db.available:
            reporter.check(
                "流水多一条 OUTBOUND",
                self._ledger_count(self.ticket_id) == before_ledger + 1,
                f"{before_ledger} → {self._ledger_count(self.ticket_id)}",
            )
            reporter.equal(
                "最后一条流水是 OUTBOUND",
                self.db.ledger(self.ticket_id)[-1][0],
                "OUTBOUND",
            )
        else:
            reporter.skip("流水多一条 OUTBOUND", f"无数据库：{self.db.reason}")

        loaded = self.api.post(
            f"/api/shipyard/outbound/orders/{self.c_order_id}/loading",
            {"idempotency_key": _key("loading"), "notes": "B58 冒烟装车"},
        )
        if not reporter.check(
            "装车确认 200",
            loaded.ok,
            f"HTTP {loaded.status} {loaded.summary()}",
        ):
            return
        loaded_order = self.api.get(_order_path(self.c_order_id))
        reporter.equal(
            "订单变 LOADED",
            (loaded_order.data or {}).get("order", {}).get("status"),
            "LOADED",
        )
        self.affected.append(
            f"再出库 {self.ticket_no} → 新单 {order_no}"
            f"（任务 {task['task_no']}，{len(exceptions)} 托异常放行）"
        )
        self.ids["order"].append((str(self.c_order_id), str(order_no)))
        self.ids["task"].append((str(task["task_id"]), str(task["task_no"])))
        self.ids["ticket"].append((str(self.ticket_id), str(self.ticket_no)))

    # -- D 撤销链 ---------------------------------------------------------
    def stage_d(self) -> None:
        reporter = self.reporter
        reporter.section("D 撤销链（B26/B41）")
        if not self.apply:
            reporter.plan("POST", "/api/shipyard/outbound/orders/<id>/unload",
                          "撤装车")
            reporter.plan("POST", "/api/shipyard/outbound/tasks/<id>/reverse",
                          "撤销出库")
            reporter.plan(
                "POST", "/api/shipyard/outbound/reversals/<id>/restock", "回库"
            )
            reporter.skip("D 撤销链", "dry-run 不写")
            return
        if not getattr(self, "c_order_id", None) or not getattr(
            self, "c_task_id", None
        ):
            reporter.skip("D 撤销链", "C 没有完成，跳过")
            return

        unload = self.api.post(
            f"/api/shipyard/outbound/orders/{self.c_order_id}/unload",
            {"reason": "B58 冒烟：撤装车验证 B41"},
        )
        if not reporter.check(
            "撤装车 200",
            unload.ok,
            f"HTTP {unload.status} {unload.summary()}",
        ):
            return
        after_unload = self.api.get(_order_path(self.c_order_id))
        reporter.equal(
            "订单回到 OUTBOUND",
            (after_unload.data or {}).get("order", {}).get("status"),
            "OUTBOUND",
        )

        reverse = self.api.post(
            f"/api/shipyard/outbound/tasks/{self.c_task_id}/reverse",
            {"reason": "B58 冒烟：撤装车后撤销出库"},
        )
        if not reporter.check(
            "撤销出库 200",
            reverse.ok,
            f"HTTP {reverse.status} {reverse.summary()}",
        ):
            return
        reporter.equal(
            "任务 REVERSED",
            (reverse.data or {}).get("task", {}).get("status"),
            "REVERSED",
        )
        reporter.equal(
            "票 EXCEPTION",
            self._reload_ticket().get("status"),
            "EXCEPTION",
        )
        reversal_id = (reverse.data or {}).get("reversal", {}).get("reversal_id")
        if not reporter.check("拿到撤销记录 id", bool(reversal_id), str(reversal_id)):
            return

        restock = self.api.post(
            f"/api/shipyard/outbound/reversals/{reversal_id}/restock",
            {"note": "B58 冒烟：货未离场，回库"},
        )
        if not reporter.check(
            "回库 200",
            restock.ok,
            f"HTTP {restock.status} {restock.summary()}",
        ):
            return
        reporter.equal(
            "票回到 IN_STOCK",
            self._reload_ticket().get("status"),
            "IN_STOCK",
        )
        self._check(
            "托盘全部 STORED",
            "SELECT count(*) FROM shipyard_pallet_units "
            f"WHERE ticket_id = {_q(self.ticket_id)} AND status <> 'STORED'",
            "0",
        )
        self.affected.append(
            f"撤销链 {self.ticket_no}：撤装车 → 撤销出库 → 回库"
            f"（reversal {reversal_id}）"
        )
        self.ids["reversal"].append((str(reversal_id), str(self.ticket_no)))

    # -- 收尾 -------------------------------------------------------------
    def finish(self, before_counts: dict | None) -> None:
        reporter = self.reporter
        reporter.section("E 收尾")
        print("  本次改动：")
        if self.affected:
            for line in self.affected:
                print(f"    - {line}")
        else:
            print("    - 无（dry-run / 全部跳过）")
        if before_counts is not None and self.db.available:
            after = self.db.counts()
            changed = [
                f"{name} {before_counts[name]} → {after[name]}"
                for name in COUNT_TABLES
                if before_counts.get(name) != after[name]
            ]
            if changed:
                print("  行数变化：")
                for line in changed:
                    print(f"    - {line}")
            else:
                print("  行数变化：0（前后一致）")
            if not self.apply:
                reporter.check(
                    "dry-run 未写入任何数据（行数前后一致）",
                    not changed,
                    "；".join(changed),
                )
        print("\n  受影响 id（按 id 精确处理；脚本不删除任何行）：")
        labels = {
            "ticket": "票 ticket",
            "order": "出库单 order",
            "task": "任务 task",
            "manifest": "清单 manifest",
            "return": "退回 return",
            "reversal": "撤销 reversal",
        }
        printed = False
        seen: set[tuple[str, str]] = set()
        for key, label in labels.items():
            for object_id, note in self.ids[key]:
                if (key, object_id) in seen:
                    continue
                seen.add((key, object_id))
                print(f"    {label}: {object_id}  # {note}")
                printed = True
        if not printed:
            print("    - 无（dry-run / 全部跳过）")
        ledger_rows = self._new_ledger_rows()
        if ledger_rows:
            print("  新增库存流水：")
            for ledger_id, source_type, delta in ledger_rows:
                print(f"    ledger_id={ledger_id} {source_type} {delta}")
        print(
            "\n  复原说明：本次只新增/改动上面列出的行；脚本不执行 "
            "pg_restore / DROP / DELETE，也不终止其他连接。"
        )
        if self.ids["return"]:
            print(
                "    核对命令（只读）：docker exec sentry-api psql "
                '"$DATABASE_URL" -c "SELECT * FROM shipyard_outbound_returns '
                f"WHERE return_id = '{self.ids['return'][0][0]}'\""
            )
        if self.ids["order"]:
            print(
                "    核对命令（只读）：docker exec sentry-api psql "
                '"$DATABASE_URL" -c "SELECT * FROM shipyard_outbound_orders '
                f"WHERE outbound_order_id = '{self.ids['order'][0][0]}'\""
            )
        print(
            "    整库恢复（pg_restore --clean）会 drop 全部对象并踢掉连接，"
            "dev 库共享，禁止使用；是否清理上面这些行由负责人按 id 决定。"
        )
        print(
            "\n  说明：重复 --apply 会识别已回库的票并跳过 A/B，直接跑 C/D；"
            "若想再验 A/B，需先让一张票重新处于「LOADED 单 + OUTBOUND 任务」。"
        )

    def _new_ledger_rows(self) -> list[tuple[str, str, str]]:
        if not self.db.available or self.ledger_max_before is None:
            return []
        if not self.ticket_id:
            return []
        rows = self.db.query(
            "SELECT ledger_id, source_type, quantity_delta "
            "FROM shipyard_stock_ledger "
            f"WHERE ticket_id = {_q(self.ticket_id)} "
            f"AND ledger_id > {int(self.ledger_max_before)} "
            "ORDER BY ledger_id"
        )
        return [(row[0], row[1], row[2]) for row in rows]


def _production_sources(container: str) -> list[str]:
    sources = []
    host_flag = (os.environ.get("FLASK_ENV") or "").strip().lower()
    if host_flag:
        sources.append(f"宿主 FLASK_ENV={host_flag}")
    if shutil.which("docker"):
        try:
            proc = subprocess.run(
                ["docker", "exec", container, "printenv", "FLASK_ENV"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            value = (proc.stdout or "").strip().lower()
            if proc.returncode == 0 and value:
                sources.append(f"容器 {container} FLASK_ENV={value}")
        except (OSError, subprocess.SubprocessError):
            pass
    return sources


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def loopback_host(base_url: str) -> bool:
    """True only for this machine: 127.0.0.1 / localhost / ::1."""
    host = urllib.parse.urlsplit(base_url).hostname or ""
    return host.lower() in LOOPBACK_HOSTS


def print_apply_banner(args) -> None:
    """Loud banner so a real write run is never mistaken for a dry-run."""
    line = "!" * 72
    print(line)
    print(f"!! APPLY（会写库）· 目标 {args.base_url} · 仓库 {args.warehouse_id} · --apply")
    print(line)


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="船厂出库端到端冒烟（A 装车闸门 / B 退回入库 / C 再出库 / D 撤销链）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正写库；不加则只读预览（默认）",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="允许 --apply 指向非本机地址（默认拒绝，防止误写远端库）",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:5000")
    parser.add_argument("--username", default="demo_shipyard_manager")
    # 仅本地演示账号的口令（不是生产凭据，生产环境由部署注入）。
    parser.add_argument("--password", default="ShipyardDemo2026!")
    parser.add_argument("--warehouse-id", type=int, default=1)
    parser.add_argument("--ticket-id", default=None,
                        help="指定一张 IN_STOCK 的票，跳过自动发现")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--retries",
        type=int,
        default=1,
        help="502/503 或 GET 连接失败时的重试次数",
    )
    parser.add_argument("--db-container", default="sentry-api",
                        help="执行只读 SQL 的容器（内含 psql）")
    parser.add_argument("--no-db", action="store_true",
                        help="跳过数据库断言，只用接口断言")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.apply and not loopback_host(args.base_url) and not args.allow_remote:
        print(
            f"拒绝：--apply 只允许指向本机（127.0.0.1 / localhost / ::1），"
            f"当前是 {args.base_url}；确认要写远端环境请显式加 --allow-remote。",
            file=sys.stderr,
        )
        return 2
    mode = "APPLY（会写库）" if args.apply else "DRY-RUN（只读）"
    print("=" * 72)
    print(f"B58 船厂出库端到端冒烟 · {mode}")
    print(f"目标 {args.base_url} · 仓库 {args.warehouse_id} · 账号 {args.username}")
    print("=" * 72)
    if args.apply:
        print_apply_banner(args)

    for source in _production_sources(args.db_container):
        if source.endswith("=production"):
            print(f"拒绝在 production 上运行：{source}", file=sys.stderr)
            return 2

    db = Db.discover(args.db_container)
    if args.no_db:
        db.available = False
        db.reason = "--no-db"
    if not db.available:
        print(f"注意：数据库断言将跳过（{db.reason}）")

    reporter = Reporter()
    smoke = Smoke(args, reporter, db)
    exit_code = 0
    before_counts = None
    try:
        if db.available:
            before_counts = db.counts()
            smoke.ledger_max_before = int(
                db.scalar(
                    "SELECT COALESCE(max(ledger_id), 0) FROM shipyard_stock_ledger"
                )
                or 0
            )
        smoke.discover()
        smoke.stage_a()
        smoke.stage_b()
        smoke.stage_c()
        smoke.stage_d()
        smoke.finish(before_counts)
    except SmokeError as exc:
        print(f"\n中止：{exc}", file=sys.stderr)
        exit_code = 1
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        exit_code = 1

    print("\n" + "-" * 72)
    print(
        f"结果：{reporter.checks - len(reporter.failures)}/{reporter.checks} PASS"
        f"，{len(reporter.failures)} FAIL，{reporter.skips} SKIP"
    )
    if reporter.failures:
        print("失败项：")
        for name in reporter.failures:
            print(f"  - {name}")
        exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
