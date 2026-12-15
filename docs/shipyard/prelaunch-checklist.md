# 部署前清单（2026-12-14）

> **结论先行**：发布结论仍是 **NO-GO**（`baseline.md`「当前发布结论」、`risk-register.md`「上线门槛」）。
> 本文把那条结论拆成可勾选、可派活的条目；研发侧已完成的部分列出来只为"可复核"，
> **不能替代**外部验收。勾选规则：有一条未完成，就不许对外说"可上线"。

## 一、研发侧已完成（部署前复核即可，不必重做）

| 项 | 现状 | 复核方式 |
| --- | --- | --- |
| 后端 | 3332 passed / 59 skipped | 见 §五 命令 |
| 管理端 | 41 文件 / 443 项；构建 JS 1,146,160 B、CSS 29,654 B | 同上 |
| 小程序 | 73 项（**未真机**，见 §三） | `node --test` |
| 数据库迁移 | `db/migrations/008…103`（95 个），迁移 101–103 各连跑两次 exit=0；空库 `db/schema.sql` 直建 exit=0 | 见 §五 |
| 端到端冒烟 | `tools/e2e_shipyard_smoke.py`：退回 → 再出库 → 装车 → 撤装车 → 撤销 → 回库，默认只读 | 见 §五 |
| 密钥扫描 | gitleaks 全历史 987 commits / 0 findings | 见 §五 |
| 安全债 | 11 条：8 已修、1 部分、**2 条接受风险**（V-006 Fernet 缓存、V-048 明文 HTTP） | `SECURITY_BACKLOG.md` |

## 二、部署前必须补齐（本仓还没做，需派活）

- [ ] **1. 生产环境变量** —— `.env.example` 共 64 项，逐项生成真实值（`openssl rand -hex 32` 等），
      **不入库、不进聊天**；`JWT_SECRET` / `SENTRY_TOKEN_PEPPER` / `SENTRY_PUBSUB_HMAC_KEY` /
      `SENTRY_ENCRYPTION_KEY` / `POSTGRES_PASSWORD` / `ADMIN_PASSWORD` / `REDIS_PASSWORD` 必须全换。
      验收：启动后 `git status` 干净、仓库里搜不到任何真实值。
- [ ] **2. 生产编排核对** —— `docker-compose.prod.yml` + `docker-compose.ops.yml`（监控/备份 sidecar）
      + `ops/backup.Dockerfile` + `proxy/nginx.conf`。确认：HTTPS 终结位置、证书、CORS 白名单、
      `API_BIND_HOST`/`ADMIN_BIND_HOST` 不对公网直开。负责人：运维。
- [ ] **2b. 依赖安装链路** —— 本机 `docker compose build api` 曾因 `pypi.org` 不可达失败（B61 记）：
      部署机必须能装 `api/requirements.txt`（含 `Pillow`），或配好可用镜像源；**镜像源不要写进仓库**。
- [ ] **3. 数据库迁移窗口** —— 迁移**不能自动回滚**（回滚 = 恢复备份）。需要：窗口、双人复核、
      迁移前后逐表行数比对、失败即回滚的判定线。`db/schema.sql` 空库直建是兜底路径，但**不等于**升级路径。
- [ ] **4. 首次计划备份 + 隔离恢复** —— 按 `recovery-drill.md` 的流程在生产**同构**环境做一遍，
      含 `pg_restore --list` 校验、SHA-256、逐表行数比对（不只是总数）。负责人：运维 + 发布负责人。
- [ ] **5. 真实告警链路** —— 按 `production-operations.md` 配置 HTTPS webhook，并制造一次真实故障 +
      一次恢复，确认收到并去重。负责人：运维。
- [ ] **6. 账号与权限** —— **禁止**使用 `demo_shipyard_*` 演示账号（脚本已拒绝 production，但人工别绕）；
      真实账号 + 角色矩阵（`ADMIN`/`SHIPYARD_MANAGER`/`RECEIVER`/`OUTBOUND`/`VIEWER`）逐个验一遍页面键。
- [ ] **7. 照片存储容量** —— `shipyard_photos.file_bytes` 是**存库的 bytea**，每托 1–3 张。
      上线前必须估算：日均托数 × 照片数 × 单张大小 × 保留期，并定清理策略。
      **PRD 开放问题 15「照片保存多久」至今没答** —— 这条不答，容量就是赌博。
- [ ] **8. 小程序上线配置** —— AppID、`request`/`uploadFile` 合法域名、隐私声明、相机权限文案。
- [ ] **9. 两项接受风险的书面确认** —— V-006（Fernet 缓存）与 V-048（明文 HTTP）必须在交接文档里点名，
      由接手方签字认可，不能静默带过。

## 三、外部依赖（不在研发手里，做不了就是做不了）

| 项 | 风险号 | 缺什么 |
| --- | --- | --- |
| 真实 OCR 识别率 | SHIP-R07 | 百度凭据 + 脱敏现场吊牌样本；字段命中率、超时、限流、错误恢复 |
| 微信真机 | SHIP-R08 | 正式 AppID + 合法域名；iOS/Android 拍照、弱网、重复点击、上传中断 |
| 船厂 UAT | SHIP-R09 | 迁移窗口、回滚演练、现场业务验收 |

**本项目提供不了真机**——这条已确认，写进交接清单由现场第一次试用覆盖；但**不能因此把它算作已完成**。

## 四、交接材料（`docs/协作/` 不入库，必须单独打包交付）

- [ ] 内部工作区另给：任务书（`计划/plans/`）、台账（`台账.md`）、`STATUS.md`、各工位 `AGENT.md`；
- [ ] 对外文档已在库内：`docs/shipyard/`（基线、接口、裁决 D-01～D-33、未完成项、风险台账、恢复演练）
      + 根目录 `HANDOFF.md`、`SECURITY_BACKLOG.md`、`SECURITY.md`；
- [ ] **未验证项清单**：真机、真实 OCR、UAT（见 §三）；
- [ ] **已知技术债**：`StatusTag.jsx` 全站状态裸码（老模块惯例）、任务状态 `EXCEPTION` 是保留值
      （无写入路径）、`.gitleaks.toml` 与 `origin/codex/feat-shipyard-prelaunch-20261109` 合并时冲突（取并集）。

## 五、验收命令（每次发版前原样跑一遍）

```powershell
# 后端全量 + 船厂套件
docker exec sentry-api sh -c 'export TEST_DATABASE_URL="${DATABASE_URL%/*}/sentry_test"; python -m pytest tests/ -q'
docker exec sentry-api sh -c 'export TEST_DATABASE_URL="${DATABASE_URL%/*}/sentry_test"; python -m pytest tests/shipyard -q'

# 管理端（必须 Node 20：本机默认 v26 会遮蔽 jsdom 的 localStorage）
docker run --rm -v "${PWD}\admin:/app" -v "sentry-admin-node-modules:/app/node_modules" -w /app -e CI=1 node:20-alpine sh -c "npm test && npm run build"

# 小程序
docker run --rm -v "${PWD}\miniprogram:/w" -w /w node:20-alpine sh -c "node --test tests/*.test.js"

# 迁移幂等（新库各跑两次）
#   逐个 psql -f 应用，任一非 0 即失败；空库另跑一次 db/schema.sql

# 端到端冒烟（默认只读；写入需 --apply 且只允许本机）
python tools/e2e_shipyard_smoke.py
python tools/e2e_shipyard_smoke.py --apply

# 密钥扫描
docker run --rm -v "${PWD}:/repo" zricethezav/gitleaks:v8.21.2 detect --source /repo --redact --exit-code 1
```

## 六、明确不在本期（避免被当成"漏做"）

部分退回、部分出库、退回质检/冻结、撤销审批流（D-03）、码头签收/回单（开放问题 13/17）、
P-04 急单派工、P-05 物料映射、P-06 金额、P-07 操作效率、P-08 自定义报表。
理由与门槛见 `open-items.md`。
