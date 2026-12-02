# 会员空间平台 · 活动报名并发与名额一致性压测（订单 2973）

本工程模拟一场容量 50 的热门活动在开放报名瞬间被 200 个虚构会员同时挤入的场景，验证“报名成功数恰好 50、候补序号连续不重号、不超卖”，并给出报名接口的 P95 与错误率。

核心实现是一个最小可运行的 FastAPI 服务（`app/`），主路径用 SQLite（WAL 文件库，零外部依赖），同时保留 PostgreSQL 16 分支；压测脚本、一致性检查脚本与报告全部可复跑。

## 目录

| 路径 | 说明 |
| --- | --- |
| `app/enrollment.py` | 报名核心：名额原子扣减、候补序号分配（并发控制方案见下文） |
| `app/models.py` | 表结构：activities（容量与计数）、enrollments（报名流水与候补序号） |
| `app/main.py` | FastAPI 路由：`POST /api/activities/{id}/enroll`、`GET /api/activities/{id}`、`/healthz` |
| `app/schema_pg.sql` | PostgreSQL 16 建表脚本（与 ORM 模型等价的约束） |
| `scripts/loadtest.py` | 压测：200 协程按固定剧本在 10 秒窗口内报名，统计成功数、候补数、序号、延迟、错误率 |
| `scripts/check_consistency.py` | 一致性检查：直接读库核对 7 项 |
| `scripts/run_all.py` | 一键复跑：压测 → 一致性检查 → 生成 AC 状态日志 |
| `reports/loadtest.txt` | 压测原始输出 |
| `reports/consistency.txt` | 一致性检查原始输出 |
| `docs/checks/ac-states.log` | AC 状态表（AC 编号 / 状态项 / 期望值 / 实测值 / 证据文件） |
| `docs/evidence/` | 干净 clone 后的复跑日志与测试输出（pytest、压测、一致性检查、AC 状态） |
| `tests/` | 单测与集成测试（19 条） |

## 运行前提

- Python 3.11+（实测 3.11.9），无需数据库服务：SQLite 由标准库 `sqlite3` 提供。
- 依赖见 `requirements.txt`：fastapi、uvicorn、sqlalchemy 2、pydantic 2、httpx、pytest。
- 只用虚构数据：会员 id 为 M000001 ~ M000200，活动名为虚构的手作工坊，不含任何客户名称。
- 配置全部从环境变量读取：`APP_DB_URL`（缺省 `sqlite:///./data/member_hub.sqlite3`）、`APP_PORT`、`APP_HOST`、`APP_SQLITE_BUSY_TIMEOUT_MS`、`APP_SQLITE_CACHE_KIB`、`APP_SQL_ECHO`。PostgreSQL 连接串只在运行时由环境变量注入，口令不写进任何文件。

## 安装与运行

```bat
python -m pip install -r requirements.txt
python -m pytest -q
python scripts/run_all.py
```

`run_all.py` 会自启动服务、跑 10 秒压测、读库做一致性检查，并刷新 `reports/` 与 `docs/checks/ac-states.log`；退出码 0 表示全部达标。

分步运行（一个终端起服务，另一个终端压测）：

```bat
set APP_DB_URL=sqlite:///./data/member_hub.sqlite3
set APP_PORT=8000
python -m app
```

```bat
python scripts/loadtest.py --base-url http://<服务主机>:8000
python scripts/check_consistency.py --activity-id act-2026-hot-050
```

## 实测结果（SQLite 主路径）

`python scripts/run_all.py` 原始输出（完整见 `reports/loadtest.txt` 与 `reports/consistency.txt`）：

- 报名成功数 50，候补人数 150，错误数 0，错误率 0.00%；
- 候补序号 1..150，连续、无重复、从 1 开始；
- 客户端墙钟延迟 P50 7.25 ms、P95 13.33 ms、P99 20.04 ms、最大 25.98 ms；
- 服务端处理延迟 P95 7.93 ms；
- 一致性检查 7/7 通过（报名计数、流水条数、候补序号、重复报名、超卖、计数器、约束）。

以上延迟数值每次运行有毫秒级浮动，判定项（50 人成功、1..150 连续、0 错误）由固定剧本保证稳定复现。

## 并发控制方案：为什么不会超卖

1. **先拿写锁再读计数**。SQLite 事务以 `BEGIN IMMEDIATE` 开启，一开始就取得数据库写锁，所有并发写者排队；PostgreSQL 分支用 `SELECT ... FOR UPDATE` 锁住活动行。不存在“两个请求同时读到 49”的窗口。
2. **条件更新用影响行数判定胜负**。扣减语句是
   `UPDATE activities SET enrolled_count = enrolled_count + 1 WHERE id = :id AND enrolled_count < capacity`，
   `rowcount == 1` 才算抢到名额，`rowcount == 0` 说明已满，转入候补。检查与自增在同一条 SQL 内完成，天然原子。
3. **数据库约束兜底**。`activities` 上有 `CHECK (enrolled_count <= capacity)`，任何绕过业务代码的写入都会被数据库拒绝；测试 `test_database_check_constraint_rejects_oversell` 用反向操作证明该约束确实会报错。
4. **名额与流水同事务提交**。扣减计数和写入报名流水在同一个事务里，要么都成功，要么都回滚，不会出现“计数加了但没写记录”或反之。

## 并发控制方案：为什么候补序号不会重号

1. **序号来自活动行上的计数器** `activities.waitlist_seq`：进入候补时执行 `UPDATE activities SET waitlist_seq = waitlist_seq + 1`，再在同事务内 `SELECT waitlist_seq` 回读后写入报名流水。回读时仍持有写锁（SQLite）或行锁（PostgreSQL），下一个请求只能拿到更大的值。
2. **唯一约束** `UNIQUE (activity_id, waitlist_no)`：即使有人手工插入重号也会被数据库拒绝；测试 `test_unique_constraint_rejects_duplicate_waitlist_number` 用反向插入证明这一点。
3. **序号从 1 连续发放**：只有抢不到名额的请求才消耗计数器，每个请求恰好消耗一次，所以序号必然是 1..N 且无空号；一致性检查 C6 比对 `waitlist_seq` 与候补人数，出现空号立即报不一致。

## 测试

| 用例 | 覆盖点 |
| --- | --- |
| `tests/test_capacity_atomic.py::test_concurrent_enroll_never_oversells` | 容量扣减原子性：200 线程同时抢 50 个名额，成功恰好 50 |
| `tests/test_capacity_atomic.py::test_conditional_update_blocks_extra_claim` | 满额后条件更新影响行数为 0 |
| `tests/test_capacity_atomic.py::test_database_check_constraint_rejects_oversell` | 反向对照：直接写越界值被 CHECK 拒绝 |
| `tests/test_waitlist_sequence.py::test_waitlist_numbers_are_contiguous_under_concurrency` | 候补序号连续：并发下恰好 1..150 |
| `tests/test_waitlist_sequence.py::test_unique_constraint_rejects_duplicate_waitlist_number` | 反向对照：重号插入被唯一约束拒绝 |
| `tests/test_concurrent_api.py` | HTTP 层并发：真实 ASGI 服务 + 32 线程并发 POST |
| `tests/test_consistency.py` | 一致性检查脚本本身：正常库全通过；人为改坏后 C1/C3/C5/C6 会变红 |

## PostgreSQL 16 对接

把 `APP_DB_URL` 指向 PostgreSQL 16 实例即可切换主路径（驱动用 `postgresql+psycopg://...`，另需安装 `psycopg[binary]`）；表结构可用 `app/schema_pg.sql` 预建，也可交给 `Base.metadata.create_all`。服务在非 SQLite 下自动改用 `SELECT ... FOR UPDATE` 行锁，其余逻辑与 SQLite 完全一致。本单验收以 SQLite 为基准，PostgreSQL 分支未在本环境实跑（见正文“未做到与边界”）。

## S3-MINI（会员小程序 v1）对接点

本单用 mock 代替 S3-MINI，对接点集中在两处：

1. **身份**：小程序在请求体里带 `member_id`（形如 `M000001`）。正式环境应由网关校验小程序登录态后注入，服务端不信任客户端自报的会员 id；本单只做格式校验，其余由 mock 补齐。
2. **结果回显**：报名接口返回 `status`（enrolled 或 waitlisted）、`waitlist_no`、`enrolled_count`、`capacity`，小程序据此展示“报名成功”或“候补第 N 位”。

替换 mock 时只需把 `app/main.py` 里的会员 id 校验换成网关签发的身份，或在请求进入前加一层登录态中间件，报名核心逻辑无需改动。

## 复现清单

1. `python -m pip install -r requirements.txt`
2. `python -m pytest -q` → 19 passed
3. `python scripts/run_all.py` → 退出码 0，刷新 `reports/loadtest.txt`、`reports/consistency.txt`、`docs/checks/ac-states.log`
4. 重复第 3 步任意次，判定项恒为：报名成功 50、候补 150、序号 1..150 连续、错误率 0.00%
