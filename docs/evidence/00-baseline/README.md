# 基线门禁实测（2026-12-09）

环境：Docker Desktop，sentry-db(postgres:16) / sentry-redis / sentry-api(python:3.11) / sentry-admin(node20 构建，127.0.0.1:8090)
锚点：main @ cf1049f

| 项 | 命令 | 结果 |
| --- | --- | --- |
| 后端全量 | pytest tests/ -q（TEST_DATABASE_URL=sentry_test） | 3052 passed, 59 skipped, 11 warnings, 335.8 s |
| 船厂专项 | pytest tests/shipyard -q | 58 passed, 15.9 s |
| 船厂 E2E | python tests/e2e_shipyard_http.py | exit 0，invariants.passed=true，order_status=LOADED |
| 管理端 | npm ci + npm test（node:20-alpine） | 33 文件 / 201 项通过，11.6 s |
| 小程序 | node --test tests/*.test.js（node:20-alpine） | 34 passed，0.4 s |
| API 健康 | GET /api/health | 200 {"service":"sentry-wms","status":"ok"} |
| 管理端健康 | GET / | 200 |

全量日志见同目录 full-pytest.log。
