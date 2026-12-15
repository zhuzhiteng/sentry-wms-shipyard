# 照片治理接口（水印 / 防篡改 / 保留期 / 作废）

> 依据 **D-35**（水印范围、不做 GPS、防篡改）、**D-39**（保留 90 天、只清字节）、**D-40**（永不删行、误传作废）。
> 照片统一存 `shipyard_photos`（`file_bytes` 为图片二进制），本页四个端点都在 `photo_governance` 路由下。

## 水印

- 写入前把 `时间 · 仓库名 · 操作人` 烧进右下角（半透明底衬，字号随图缩放），再计算 `file_sha256`；
- 范围：收货四类（`PALLET`/`GROUP`/`AREA`/`DIFFERENCE`）+ 出库**异常放行**三张；
  **普通出库核销照片不加**；
- 图片解不开时按原样存并记 WARNING（不拦上传）——这是已知的弱口子，见「已知限制」。

## 只增表规则（数据库触发器 `shipyard_photos_append_only`）

- **`DELETE` 任何情况都被拒绝**；
- `UPDATE` 只放行三类：把照片绑定到单据的列（收货/出库流程用）、保留期清字节、误传作废；
- 证据列（`file_sha256`/`file_bytes`/`file_size`/`photo_kind`/`uploaded_by`/`created_at` 等）不可改。

## 端点

| 端点 | 权限 | 说明 |
| --- | --- | --- |
| `GET /api/shipyard/photos/<photo_id>/verify` | 登录 + 页面键（`inbound` 或 `shipyard-outbound`）+ 仓库隔离 | 重算哈希：`{file_sha256, computed, match, purged, voided}`；已清理时 `match=null` |
| `GET /api/shipyard/photos/retention` | 同上 | 干跑：`{retention_days, cutoff, expired_count, expired_bytes, oldest_created_at}` |
| `POST /api/shipyard/photos/purge` | 主管 / `ADMIN` + 页面键 | body `{confirm:"PURGE", limit?:1..1000}`；**只清 `file_bytes` 并写 `purged_at`**，行/哈希/元数据保留 |
| `POST /api/shipyard/photos/<photo_id>/void` | 主管 / `ADMIN` + 页面键 | body `{reason}`；**只标 `voided_at/voided_by/void_reason`**，字节不动；重复作废 409 |

- 保留期配置：环境变量 `SHIPYARD_PHOTO_RETENTION_DAYS`，默认 **90**；非法或非正数回落 90 并记 WARNING；
- 清理**不自动执行**：定时交给部署侧 sidecar；手动 `purge` 需显式 `confirm`；
- 已清理照片下载返回 **410 `photo_purged`**（不是 500）；
- `purge`/`void` 各写一条审计（`SHIPYARD_PHOTO_PURGED` / `SHIPYARD_PHOTO_VOIDED`）。

## 上传校验与已知限制

- **必须可解码**（B62）：`utils.uploads.ensure_decodable()` 在 4 个上传入口（收货吊牌识别、验收单、
  出库吊牌识别、出库异常照片）于魔数嗅探之后执行——解码格式必须与魔数一致、像素数 ≤ **64,000,000**、
  过 `verify()`（PNG CRC 级完整性）后再 `load()`；不通过一律 **415 `unsupported_file_type`**
  （消息「照片无法解析，请重新拍摄或换一张」，分辨率超限另有「照片分辨率过大」消息），**不写库**。
- **EXIF 转正**（B62）：画水印前按 EXIF 方向转正，保存**不写** orientation 标签；
  带旋转标记的 JPEG **宽高会对调**（有意，"尺寸不变"让位给"方向正确"）；
  副作用是 EXIF 整体（含拍摄时间/GPS）不再入库——对证据链是好事，但若将来要用 EXIF 时间对账需显式写回。
- **水印的 fail-open 分支**：绘制阶段若仍解码失败（通过上传校验后理论上不会发生），
  仍按原样存并记 **ERROR**「上传校验被绕过」；这条一旦在真实环境出现即视为缺陷，按缺陷处理。
- **像素上限 64 MP**（约 8000×8000）：48 MP 手机原图在范围内；超过按 415 拒绝而不是尝试解码。
