# 值班操作

展务条文发行员可在终端用 `PYTHONPATH=src python3 -m exhibitpower demo --dirty` 复核登记册变更。

1. 查看 `initial` 下的业务结果及其版本。`changes.feed.rejected` 列出应退回的数据行。
2. 使用 `current.binding` 核对新目录、词典、限制和观测世代。`signals.reason` 告知某个建议所用的兜底来源。
3. 使用新的请求编号重试被版本变化拦下的回读。若需要恢复目录内容，先通过 `versions` 取当前世代，再用 `load restore` 提交恢复请求。

`sample_data/working_register.json` 是值班开始时的登记。`sample_data/operational_changes.json` 给出来源重发、冲突条目、过期时段及迟到的观测。运行目录 `state/` 存放 SQLite 持久化数据。启用多进程查询时只共享数据库卷，避免运行中复制 WAL 文件。

## 复看归组、可确认性与巡检撤回

- 同一轮两处巡检只差几秒（默认窗口 `measurement_tolerance=3` 秒），即使跨过整分桶，也会共同进入中位数；答复每条建议的 `signals.observations` 与 `evidence_keys` 保留实际支撑样本。
- 答复中的 `confirmation` 逐条判断办理事项能否确认：`confirmed` 可照指引办理；`review_alert_exceeded`（复看间隔达到 `review_alert_minutes=25`）只保留原通告摘录作为留痕，指引要求先复看、勿按过期条件报装；观测缺失/超 TTL/schema 不兼容时同样不可确认。顶层与 `details.confirmation.confirmable_items` 给出仍可确认的事项清单。
- 撤回某条巡检记录：`PYTHONPATH=src python3 -m exhibitpower load observation_withdraw sample_data/observation_withdrawal.json --db state/desk.sqlite3`（HTTP 走 `POST /api/admin/observation_withdraw`，需 operator key）。依赖该记录的旧回执回读返回 409 `observation_withdrawn`；不依赖它的其他回执照常。撤回按身份幂等，不覆盖已签发回执。
- 上述行为的回归用例在 `tests/test_review_confirmation.py`，可随 `pytest -q` 或 `python3 -m unittest` 一起运行。
