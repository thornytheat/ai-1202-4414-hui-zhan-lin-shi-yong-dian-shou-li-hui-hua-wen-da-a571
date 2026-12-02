"""Per-item confirmability judgment for the temporary-power answer.

The answer always keeps the exact cited circular span as traceable evidence, but
a handling item is only *confirmable* when its circular is currently admissible
and its latest re-review signal is inside the alert line. When the re-review
interval crosses the alert threshold, copying the original circular verbatim
could send exhibitors to apply under stale conditions; the verdict therefore
carries an explicit, actionable instruction instead of an unconditional pass.
"""

from ..circular_age.history import review_alert_minutes

STATUS_CONFIRMED = 'confirmed'
STATUS_ALERT_EXCEEDED = 'review_alert_exceeded'
STATUS_NO_RECENT_INSPECTION = 'no_recent_inspection'
STATUS_INSPECTION_EXPIRED = 'inspection_ttl_expired'
STATUS_SCHEMA_INCOMPATIBLE = 'observation_schema_incompatible'
STATUS_EVIDENCE_UNAVAILABLE = 'evidence_unavailable'

UNAVAILABLE_STATUS = {
    'no_observation_as_of': STATUS_NO_RECENT_INSPECTION,
    'expired_observation': STATUS_INSPECTION_EXPIRED,
    'incompatible_schema': STATUS_SCHEMA_INCOMPATIBLE,
}

ACTION_APPLY = 'apply_per_circular'
ACTION_RECHECK = 'recheck_before_apply'


def supporting_samples(feature):
    return [{'origin': origin, 'sampled': sampled} for origin, sampled in feature.observations]


def _kw(value, fallback):
    if value is None:
        return f'{fallback:g}'
    return f'{float(value):g}'


def build_confirmation(candidate, view, settings, quote=None):
    entry = candidate.entry
    feature = candidate.feature
    threshold = review_alert_minutes(settings)
    observed = float(feature.value)
    rounded_minutes = round(observed)
    requested_kw = getattr(getattr(view, 'demand', None), 'recognised_load_kw', None)
    requested_text = _kw(requested_kw, entry.recognised_load_kw)
    band_text = f'{entry.recognised_load_kw:g}'
    window_text = f'{entry.begins_at}–{entry.retires_at}'
    samples = supporting_samples(feature)
    sample_desc = '、'.join(f'{sample["origin"]}@{sample["sampled"]}' for sample in samples) or '最近一次巡检'
    quote_text = (quote or '').strip()
    quote_core = quote_text.rstrip('。！？!?；;')

    verdict = {
        'identifier': entry.section_ref,
        'title': entry.circular_heading,
        'source': entry.source,
        'confirmable': False,
        'status': STATUS_EVIDENCE_UNAVAILABLE,
        'action': ACTION_RECHECK,
        'alert_threshold_minutes': threshold,
        'observed_minutes': observed,
        'rounded_minutes': rounded_minutes,
        'evidence_reason': feature.reason,
        'signal_source': feature.source,
        'supporting_samples': samples,
        'guidance': '',
    }

    if feature.reason is not None:
        verdict['status'] = UNAVAILABLE_STATUS.get(feature.reason, STATUS_EVIDENCE_UNAVAILABLE)
        verdict['guidance'] = (
            f'暂不能确认《{entry.circular_heading}》（编号 {entry.section_ref}，来源 {entry.source}）仍可按原条件报装：'
            f'当前没有可采用的近期巡检观测（{feature.reason}，目录兜底 {entry.recorded_review_minutes:g} 分钟）。'
            f'请在布展前联系 {entry.source} 完成现场复看，核验通告现行有效且条文覆盖申请功率 {requested_text}kW 后，'
            f'再办理“临电开户”。'
        )
        return verdict

    if rounded_minutes >= threshold:
        verdict['status'] = STATUS_ALERT_EXCEEDED
        verdict['guidance'] = (
            f'复看间隔 {observed:g} 分钟（取整 {rounded_minutes}）已达到或超过警戒值 {threshold:g} 分钟，'
            f'支撑样本：{sample_desc}。《{entry.circular_heading}》（编号 {entry.section_ref}，来源 {entry.source}）'
            f'的摘录仅作为有据可查的历史依据，其中报装条件可能已经变化；请勿照抄原通告按过期条件报装。'
            f'请在布展前联系 {entry.source} 或展务临电受理员安排即时复看，取得新的有效确认后，'
            f'再以新的申请编号提交“临电开户”（申请功率 {requested_text}kW，该条文覆盖 {band_text}kW，'
            f'通告有效期 {window_text}）。'
        )
        return verdict

    verdict['confirmable'] = True
    verdict['status'] = STATUS_CONFIRMED
    verdict['action'] = ACTION_APPLY
    clause = f'原文摘录：「{quote_core}」。' if quote_core else '请以通告原文为准。'
    verdict['guidance'] = (
        f'该办理事项现在可以确认，展商可照此办理：依据《{entry.circular_heading}》'
        f'（编号 {entry.section_ref}，来源 {entry.source}），{clause}'
        f'请在布展报装前按条文要求备齐材料，填报展位号与额定功率；申请功率 {requested_text}kW '
        f'不超过该条文覆盖的 {band_text}kW，通告有效期 {window_text}（[opens, closes) 半开区间），'
        f'并按 {entry.source} 的受理安排提交“临电开户”。'
    )
    return verdict


def confirmation_summary(confirmations, settings):
    threshold = review_alert_minutes(settings)
    confirmable_items = [item['identifier'] for item in confirmations if item['confirmable']]
    unconfirmed_items = [
        {'identifier': item['identifier'], 'status': item['status'], 'action': item['action'],
         'observed_minutes': item['observed_minutes'], 'guidance': item['guidance']}
        for item in confirmations if not item['confirmable']
    ]
    return {
        'alert_threshold_minutes': threshold,
        'confirmable_items': confirmable_items,
        'unconfirmed_items': unconfirmed_items,
        'confirmable_count': len(confirmable_items),
        'unconfirmed_count': len(unconfirmed_items),
        'instructions': [item['guidance'] for item in confirmations],
    }
