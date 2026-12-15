# 出库撤销 设计

> 状态：已定案（2026-12-10）。实现：批次 26（后端）/ 27-F（前端）。
> 需求原文未定义的事项见 [裁决记录](decision-log.md)。

## 一、术语

| 词 | 含义 |
| --- | --- |
| 票（票货） | 入库清单确认时由清单行生成（`shipyard_cargo_tickets`）；出库时一票对应一个出库任务 |
| 核销 | 现场拍齐吊牌、点「已出库」：任务置 `OUTBOUND`、扣 `on_hand_quantity`、写 `OUTBOUND` 流水（`shipyard_outbound_confirmations.outbound_at`） |
| 装车 | 整张出库单一次确认：写 `shipyard_outbound_loading_confirmations`，单据置 `LOADED`（`loaded_at`） |

## 二、规则

| # | 规则 |
| --- | --- |
| 1 | 撤销粒度为单张票货（一个出库任务）；一票多托整票撤销 |
| 2 | 撤销即刻生效，无审批环节 |
| 3 | 撤销不动库存、不写库存流水 |
| 4 | 撤销后任务 `REVERSED`、票货 `EXCEPTION`（待处置） |
| 5 | 撤销单独立存放，带状态、发起人、创建时间、处置人、处置时间 |
| 6 | 撤销不改出库单与装车确认，仅在单据详情标记「含已撤销票」 |
| 7 | 处置由人工决定，两个动作：重新入库 / 退回客户 |
| 8 | 重新入库：库存加回、写 `RESTOCK` 流水、票货回 `IN_STOCK` |
| 9 | 退回客户：票货置 `CANCELLED`，库存与流水都不动 |
| 10 | 撤销单创建满 7 天未处置，在列表标红提醒，不阻断、不自动处置 |
| 11 | 不采集撤销照片 |
| 12 | 一张任务只能撤一次 |

## 三、状态机

```text
任务   PENDING ──核销──> OUTBOUND ──撤销──> REVERSED
票货   IN_STOCK/ALLOCATED ──核销──> OUTBOUND ──撤销──> EXCEPTION
撤销单 ACTIVE ──重新入库──> RESTOCKED   （票货 → IN_STOCK）
          └────退回客户──> RETURNED     （票货 → CANCELLED）
```

已处置的撤销单再处置 → 409。

## 四、口径

- 撤销后该票不计入在库，也不计入已出库，单独计为「待处置」；
- 库存流水新增类型 `RESTOCK`（现有为 `RECEIPT/OUTBOUND/ADJUSTMENT`）；
- 所有动作写 `audit_log`：`entity_id=0`，票号与单号放 details。

## 五、接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/shipyard/outbound/tasks/<task_id>/reverse` | 撤销，body `{reason}` |
| GET | `/api/shipyard/outbound/reversals` | 撤销单列表，`warehouse_id` + 可选 `status/limit/offset` |
| POST | `/api/shipyard/outbound/reversals/<id>/restock` | 处置：重新入库，body `{note?}` |
| POST | `/api/shipyard/outbound/reversals/<id>/return` | 处置：退回客户，body `{note?}` |

## 六、不做

- 装车确认撤销、发运/交接状态、红冲凭证；
- 撤销照片、整单批量撤销、撤销统计报表。
