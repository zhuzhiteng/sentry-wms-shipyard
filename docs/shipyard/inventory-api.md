# 船厂库存、改派、盘点与收货差异单 API

> 适用范围：船厂域库存类只读查询、区域改派、盘点、收货差异单。
> 出库相关见 [formal-outbound-api.md](formal-outbound-api.md)，入库清单与验收单见 [inbound-api.md](inbound-api.md)。
> 所有路径前缀 `/api/shipyard`；权限为「登录 + 页面键 + 角色 + 仓库」四层，逐条注明。

## 一、库存查询

页面键 `inventory`，只读。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/inventory/tickets` | 票货列表：`warehouse_id` 必填，可选 `q`/`status`/`zone_id`/`bin_id`/`limit`/`offset` |
| GET | `/inventory/tickets/<ticket_id>` | 票货详情，含 `pallets[]`、照片与快照字段 |
| GET | `/inventory/summary` | 区域汇总：`as_of` + `zones[]` + `totals` |
| GET | `/inventory/bins` | 本仓库位列表，默认只返回启用；`include_inactive=true` 含停用 |

跨仓库一律 404（不泄露存在性）。

## 二、区域改派

角色 `SHIPYARD_MANAGER`（`ADMIN` 放行）+ 页面键 `inventory`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/inventory/tickets/<ticket_id>/move` | body `{bin_id, reason}`；只允许 `IN_STOCK`/`PARTIAL`，同库位 409 `ticket_move_noop`，停用 409 `bin_inactive`，他仓/不存在 404 `bin_not_found` |
| GET | `/inventory/tickets/<ticket_id>/moves` | 改派历史，倒序 |

改派只改票货的库位与路径快照，**不改数量、不写库存流水、不碰托盘与出库任务快照**。口径见 [D-12](decision-log.md)。

## 三、盘点

角色 `SHIPYARD_MANAGER`（`ADMIN` 放行）+ 页面键 `inventory`；列表/详情只读放行。
状态：`DRAFT → SUBMITTED → APPROVED`，`DRAFT`/`SUBMITTED` 可 `CANCELLED`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/inventory/counts` | body `{warehouse_id, zone_id, note?}`；按区域快照在库票货（`IN_STOCK`/`PARTIAL` 且库存 > 0） |
| GET | `/inventory/counts` | 列表，按 `created_at DESC`；可选 `status` |
| GET | `/inventory/counts/<count_id>` | 详情 `{session, lines}` |
| PUT | `/inventory/counts/<count_id>/lines` | body `{lines:[{line_id, counted_quantity|null, note?}]}`；仅 `DRAFT`，否则 409 `count_not_editable` |
| POST | `/inventory/counts/<count_id>/submit` | 仅 `DRAFT`；有未录入行 → 409 `count_lines_incomplete`（带 `line_ids`） |
| POST | `/inventory/counts/<count_id>/approve` | 仅 `SUBMITTED`；按差异写 `ADJUSTMENT` 流水并覆盖库存，返回 `{session, applied, skipped}` |
| POST | `/inventory/counts/<count_id>/cancel` | 仅 `DRAFT`/`SUBMITTED`；不写流水 |

盘点**不冻结库存**（D-17）；确认时按当时账面重算差异，票货已不在库则整单 409。
票货 `on_hand_quantity` 上界已放宽为 `>= 0`，盘盈允许大于累计实收（D-20）。

## 四、收货差异单

读：登录 + 页面键 `inbound`；写（关闭、回填）：另需 `SHIPYARD_MANAGER`（`ADMIN` 放行）。
状态只有 `OPEN → CLOSED`（关闭即冻结归档）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/inbound/receipt-exceptions` | 列表 `{items,total}`；`warehouse_id` 必填，可选 `status`/`manifest_id`/分页 |
| GET | `/inbound/receipt-exceptions/<exception_id>` | 详情 `{exception, material_lines[], ticket_lines[], totals}` |
| POST | `/inbound/receipt-exceptions/<exception_id>/close` | body `{resolution, note?}`；`resolution ∈ REPLENISHED/ACCEPTED/RETURNED/ADJUSTED/QUARANTINED`；非 `OPEN` → 409 |
| POST | `/inbound/receipt-exceptions/backfill` | body `{warehouse_id}`；为历史已确认清单补建，返回 `{created, scanned}`，幂等 |

- 一张入库清单一张差异单（`UNIQUE(manifest_id)`），多次到货累加到同一张；
- 行分两类：`MATERIAL`（送货单号 × 物料 × 规格，承载合格/不合格与原因）与 `TICKET`（票货实收）；
- 建档入口两个：验收单上传/修正保存后、票货收货确认后；均为 best-effort，失败只记 warning，不阻断原流程；
- 重复上传同一行键**覆盖不累加**；`totals.short_delivery` 为负表示超交；
- 不写库存流水、不改票货数量、不改缺件状态机，缺件仍走既有五状态机并可由行上的 `shortage_status` 关联。
- 口径见 [D-19](decision-log.md)。

## 五、在库票手动拆票

`POST /api/shipyard/inbound/tickets/<ticket_id>/split`

```json
{ "tag_suffixes": ["1-1", "1-2"], "reason": "急单先提这两托" }
```

按**托**选，把一张在库票拆成两张：权限 `SHIPYARD_MANAGER`（`ADMIN` 直通）+ 页面键 `inventory` + 仓库隔离。
只能拆 `IN_STOCK`/`PARTIAL`；`QUARANTINED`/`ALLOCATED`/`OUTBOUND`/`EXPECTED` → 409 `ticket_state_conflict`。

- 数量按选中托的份额切分（`_pallet_shares(on_hand, 托数)`，末托吸收舍入余数），`Σ` 守恒；
- 新票 `part_index` 递增、`split_from_ticket_id` 指向原票、同区同库位同状态、新 `stock_lot_number`；
  选中托的 `ticket_id` 改归新票；原票三数量同步扣减；
- 写一条 `shipyard_ticket_splits` 与审计 `SHIPYARD_TICKET_SPLIT`；**不写库存流水**（在库总量不变）；
- 选择非法（空/重复/不属于本票/**全选拆空**）→ 400 `ticket_split_selection_invalid`；
- 拆完两张票都自然在分配候选里（分配查询按状态过滤，不用改）；
- 这是**通用能力**，任何需要拆票的场景都能用（D-44/D-45）。

## 六、报表（34）

全部 `GET`、只读，页面键 `inventory`，`warehouse_id` 必填（跨仓 403）。不做金额与操作效率（D-22）。

| 方法 | 路径 | 返回要点 |
| --- | --- | --- |
| GET | `/reports/receiving` | 今日收货：待收票数、今日已收票数、缺件票数、部分补货票数、未关闭差异单数、`as_of` |
| GET | `/reports/undelivered` | 未到货明细（分页）：清单号/送货单号/厂家/船号/工程号/物料/品名/单位/计划量/已到量/欠交/预计到货日/逾期天数 + `totals` |
| GET | `/reports/outbound` | 今日出库：待出库任务、进行中/部分/已出库/已装车单数、缺货行数 |
| GET | `/reports/by-ship` | 按船号库存：船号/票数/托盘数/在库件数 + `totals`（无金额） |
| GET | `/reports/exception-aging` | 未关闭差异单按天数倒序；`manufacturer_names` 为数组（多厂家）或 `null`（未归属） |
| GET | `/reports/count-accuracy` | 盘点准确率：盘点单数、差异行数、差异数量合计（绝对值求和）、调整流水条数；`days` 默认 30 |
| GET | `/reports/quality` | 厂家质量：到货票数、少件票数/数量、错件次数、准时/迟到票数、准时率（分母 0 为 `null`） |

口径说明：

- 「待收货」= 票货 `EXPECTED`/`PARTIAL` 且实收小于计划；
- 「缺件」只计未关闭的缺件态（`REPLENISHED` 不计）；
- 准时率以**首次收货时间**对比预计到货日，预计日缺失的票货不计入分子分母；
- 错件次数来自 `shipyard_label_mismatches`（D-23）：吊牌字段与票货不符即记一条并**拒收**，行为不变；
- 差异行上的厂家/船号只在建档时写入，历史行保持 `null`。

## 七、当前限制

- 差异单只有后端与列表接口，现场端界面未做；
- 盘点不冻结库存，也不阻断出库；
- 没有盘点/差异的统计报表（并入 B-12 报表方向）。
