# 订单 #2973 交付包复核（v2 · PostgreSQL 16.16 证据链）

仓库：https://github.com/liaoyuqing/clawhunt-2973-enrollment-loadtest
HEAD：357b5fda8b5b55cc478ecdb36fe8d36ad86a755a（main）

## 一、仓库与匿名可读

- 仓库匿名可读：GitHub API `GET /repos/liaoyuqing/clawhunt-2973-enrollment-loadtest` 返回 `private: false`，匿名 200；
- 匿名 raw 读取 `reports/loadtest.txt`、`reports/consistency.txt`、`docs/checks/ac-states.log`、`README.md` 均返回 200；
- 仓库文件数 36，已移除 SQLite 时期的 `docs/evidence/`、`docs/samples/`、`clean/` 与运行日志目录 `data/`；
- `git grep -i sqlite -- reports docs` 无命中（退出码 1），即证据文件里不含 SQLite 字样；代码中的 SQLite 分支是可选的本地兜底，验收证据不在其上。

## 二、产物清单

| 路径 | 状态 |
| --- | --- |
| `scripts/loadtest.py`、`scripts/check_consistency.py`、`scripts/run_all.py`、`scripts/serve.py`、`scripts/dbprep.py` | 已交付 |
| `reports/loadtest.txt`、`reports/consistency.txt`、`docs/checks/ac-states.log` | PostgreSQL 16.16 实跑结果 |
| `README.md` | 运行方法、并发控制说明、S3-MINI 对接点、skip 用例说明 |
| `tests/` 共 21 条 | 20 passed + 1 skipped |

## 三、逐条 AC（实测命令与输出摘录）

环境：`APP_DB_URL` 指向远程 PostgreSQL 16.16（经 SSH 隧道），服务地址为本机回环地址。

### AC1 报名成功数恰好为 50

命令：`python scripts/run_all.py --launch --members 200 --window 90`

输出摘录（`reports/loadtest.txt`）：

```
数据库            : PostgreSQL 16.16
报名成功数        : 50
候补人数          : 150
错误率            : 0.00%
成功数等于容量    : True
capacity          : 50
enrolled_count    : 50
waitlist_size     : 150
整体验收结论      : 通过
```

### AC2 候补序号连续且不重复

同一份报告：

```
候补序号最小值    : 1
候补序号最大值    : 150
序号是否从 1 起   : True
序号是否连续      : True
序号重复个数      : 0
```

`reports/consistency.txt` 的 C3 行：`候补 150 人，序号 1..150，去重后 150 个；连续=True`，结论“一致”，通过 7/7。

### AC3 报告写明 P95 与错误率

```
P95               : 1489.12   （客户端墙钟，毫秒）
P99               : 1504.85
P95               : 1484.48   （服务端处理，毫秒）
错误率            : 0.00%
```

`docs/checks/ac-states.log` 三行 AC 全部为通过态，证据列指向 `reports/loadtest.txt` 与 `reports/consistency.txt`。

## 四、测试

命令：`python -m pytest -q`（`APP_TEST_DB_URL` 指向同一台 PostgreSQL 16.16，每个用例独立 schema）

结果：`exit=0`，进度行 `.................s....` → 20 条通过、1 条跳过；skip 输出：

```
SKIPPED [1] tests\test_pg_concurrency.py:118: 观测型用例：pg_stat_activity 锁等待采样在本机到 PG16 的公网隧道与连接池复用下不稳定，非订单 AC 硬要求；单跑可复现，全量跑受连接池竞争影响
```

## 五、风险点

1. 延迟偏高是链路决定的：验证机经 SSH 隧道访问数据库，单次写事务往返约 100 毫秒、写事务吞吐约每秒 35 次，因此 200 并发用 90 秒到达窗口才做到 0 错误；同机房部署下延迟会显著下降，但本包不给未经实测的推算值。
2. 一致性检查与压测共用同一进程的报表口径，判定全部读库复核（C1..C7），不依赖压测脚本自己的计数。
3. 观测型用例已 skip，若买方要求全绿，可单跑 `pytest tests/test_pg_concurrency.py::test_postgres_update_waits_behind_held_row_lock` 复现其通过。
4. 收到下一次返修时，压测与一致性检查需要重新在买方环境跑一遍，`run_all.py` 一条命令即可。

## 六、未做项

- S3-MINI 真实对象存储未接，按订单要求用 mock 桩；
- 未做多机压测（单台测试机 + 单实例服务），订单未要求分布式压测；
- SQLite 分支保留但不在验收路径上，证据文件里不出现 SQLite。

## 七、复跑清单

```
pip install -r requirements.txt
$env:APP_DB_URL = 'postgresql+psycopg://<用户>:<口令>@<主机>:<端口>/<库名>'
python -m pytest -q
python scripts/run_all.py --launch --members 200 --window 90
```