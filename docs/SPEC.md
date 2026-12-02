# 会展临时用电受理会话问答接口约定

## 查询

请求使用 JSON 对象。`request_id` 在同一读者下唯一，完全相同的重试读取已签发回执。`subject` 关联同一次业务，`text` 是原始查询。`district`、`category` 可限制地区与用电等级，`load_kw` 描述请求规格。`amount` 与 `limit` 为正整数。`from_request` 关联本读者同一业务的前序回执。

`at` 是 UTC Unix 秒，可省略。目录、词典和观测取当时版本。历史请求仍需通过现在的授权和禁令。目录条目、关闭令和有效期均使用 `[opens, closes)`。

## 目录与限制

一个目录条目由 `identifier`、`title`、`detail`、`source`、`district`、`category`、`tags`、`audience`、`opens`、`closes`、`capacity`、`load_kw`、`quality`、`fallback`、`flags` 和 `partner` 给出。`sequence` 为来源端单调游标，`upsert` 替换条目，`withdraw` 保留游标并移出当前目录。`fallback` 的单位为 min，在没有可用观测时使用。过期的受理模板和不足以覆盖申请功率的条文不入答案。

`POST /api/admin/stage` 使用 `draft, expected_generation, changes` 准备增量，`publish` 使用 `draft, effective_at` 签发，`restore` 使用 `target_generation, expected_generation, effective_at` 恢复旧内容并保留当前游标。相同编号和版本的相同操作可重试，提交到旧世代会得到 409。`restrictions` 用 `rules` 全量替换现行限制，包含 `kind, selector, subject, opens, closes, reason`。授权的 `subject` 为 `principal:role`，角色须出现在条目 `audience`。

## 检索与在线特征

主通道采用BM25L 长文修正，只统计可见且通过准入的目录。第二候选来源为 `part_tokens`。系统以 `weight / (rrf_floor + rank)` 合并两个通道，原始分数不跨通道直接比较。名次和平分按标识稳定打破。

`observations` 用 `rows` 追加 `verified_minutes`，包含 `identifier, field, sampled, received, schema, unit, value, origin`。`lexicon` 用 `entries` 提交 `source, target, priority, scope`。两者均带 `expected_generation` 与 `effective_at`。第 2 版使用 min，第 1 版的 s 按 `legacy_factor` 转换。采样与交付两时刻都不晚于查询时才可用，并受 `feature_ttl` 约束。最近一次巡检按秒级邻近窗口（`measurement_tolerance`，单位秒，默认 3）归组：同一轮两处巡检只差几秒时，即使 `sampled // 60` 落在不同整分桶，也共同进入中位数与 `signals.observations` 证据列表；窗口按相邻样本间隔链式闭合，跨轮的旧样本不混入。晚到样本只要 `received` 不晚于新答复的查询时刻，即可用于新请求；它不改变、不覆盖已签发回执。

## 巡检撤回与回读

巡检记录可经 `POST /api/admin/observation_withdraw`（别名 `observation_revoke`、`observation_revocations`、`withdraw_observation`、`revoke_observation`；CLI `load observation_withdraw`）撤回，载荷为 `{effective_at?, withdrawals: [...]}`，也可在 `observations` 载荷中放 `withdrawals` 或带 `operation:"withdraw"` 的行。撤回条目接受完整观测身份（含 `field`）、完整身份四元组或紧凑身份 `{identifier, sampled, origin?}`（缺省 `origin` 为该采样时刻的通配），按身份幂等登记到 `observation_revocations`，不抬升观测版本世代。

答复在 `details.evidence_dependencies` 与每条 `application_quotes[].signals.evidence_keys` 中绑定实际支撑中位数的样本键。回读（`GET /api/power/receipt`、同单重试、反馈前复检）发现回执引用的任一条目依赖已撤回样本时，返回 409 `observation_withdrawn` 并列出受影响标识；存储的回执不删除、不重写。不依赖被撤回记录的其他回执照常 200。新答复在特征读取时按查询时刻过滤已生效撤回的样本：若某条文只剩被撤回样本，则回到目录兜底并标注证据不可用。

## 办理事项可确认性与展商指引

每条 `application_quotes[]` 带 `confirmable` 布尔、`guidance` 可照办文本与 `confirmation` 对象（`status, action, alert_threshold_minutes, observed_minutes, rounded_minutes, evidence_reason, supporting_samples`）；响应顶层与 `details.confirmation` 给 `confirmable_items`、`unconfirmed_items`、`instructions`，`selection` 摘要给 `confirmable_count/review_pending_count`。警戒线为设置 `review_alert_minutes`（默认 25，与 `signal_summary.power_publications_to_recheck` 的 `round(value) >= 阈值` 一致）：实测复看间隔未超警戒且特征来自中位数时 `confirmed` / `apply_per_circular`，指引含条文原句、功率覆盖与有效期；达到或超过警戒时 `review_alert_exceeded` / `recheck_before_apply`，原摘录仍作为有据可查的证据保留，但指引明确不得照抄可能已过期的条件报装，须先联系来源或受理员复看并以新请求编号办理；观测缺失、超出 TTL 或 schema 不兼容时为 `no_recent_inspection` / `inspection_ttl_expired` / `observation_schema_incompatible`，同样不可确认。

## 签发与反馈

`application_quotes` 是最终列表，`selection` 是给展务临电受理员的业务摘要（含可确认事项清单）。`rejected` 给出过滤原因汇总，未授权条目不参与候选统计。`binding` 记录目录、词典、限制和观测版本。上游换版后旧回执返回 `edition_changed`，客户端以新请求编号重新查询；若仅因依赖的巡检记录被撤回，则返回 `observation_withdrawn`，不影响其他回执。反馈字段为 `request_id, action_id, kind, item_id, note`，同一 `action_id` 可安全重试。
摘录返回原文的半开字符区间。按条文编号引用，后续轮次重新核验现时许可。
