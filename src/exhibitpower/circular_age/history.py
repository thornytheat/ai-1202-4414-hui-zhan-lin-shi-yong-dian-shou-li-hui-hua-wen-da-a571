from collections import Counter, defaultdict
from dataclasses import asdict

from ..storage import Problem, encoded, many
from .contracts import CURRENT, LEGACY, CircularAgeFeature, CircularAgeObservation

# Two checks of the same inspection round may land a few seconds apart and even
# straddle a whole minute boundary; the pairing window is configured in seconds.
DEFAULT_ROUND_TOLERANCE_SECONDS = 3
DEFAULT_ALERT_MINUTES = 25


def observation_record_key(identity):
    """Stable canonical key for one inspection sample identity."""
    return encoded(tuple(identity))


def review_alert_minutes(settings):
    try:
        return float((settings or {}).get('review_alert_minutes', DEFAULT_ALERT_MINUTES))
    except (TypeError, ValueError):
        return float(DEFAULT_ALERT_MINUTES)


def round_tolerance_seconds(settings):
    try:
        return max(0, int((settings or {}).get('measurement_tolerance', DEFAULT_ROUND_TOLERANCE_SECONDS)))
    except (TypeError, ValueError):
        return DEFAULT_ROUND_TOLERANCE_SECONDS


def reconcile(existing, supplied):
    manual_rows = {item.unique_key: item for item in (CircularAgeObservation(**raw) for raw in existing)}
    retired = []
    grouped = defaultdict(list)
    for line, raw in enumerate(many(supplied, 'rows'), 1):
        try:
            review_span_sample = CircularAgeObservation.read(raw)
            grouped[review_span_sample.unique_key].append((line, review_span_sample))
        except Problem as error:
            retired.append({'row': line, 'reason': error.code})
    for circular_reference, group in grouped.items():
        first = group[0][1]
        existing_row = manual_rows.get(circular_reference)
        if (existing_row and existing_row != first) or any(item != first for _, item in group[1:]):
            retired.extend({'row': line, 'reason': 'conflicting_observation'} for line, _ in group)
            continue
        manual_rows[circular_reference] = first
    return [asdict(manual_rows[circular_reference]) for circular_reference in sorted(manual_rows)], sorted(retired, key=lambda x: x['row'])


def normalized(manual_row, settings):
    if manual_row.schema == 2 and manual_row.unit == CURRENT:
        review_span_value = manual_row.value
    elif manual_row.schema == 1 and manual_row.unit == LEGACY:
        review_span_value = manual_row.value * settings['legacy_factor']
    else:
        return None
    if not 0 <= review_span_value <= settings['signal_max']:
        return None
    return round(review_span_value, 8)


def select(manual_history, at, review_span_baseline, settings):
    from bisect import bisect_right

    timeline = sorted(manual_history, key=lambda obs: obs.received)
    until = bisect_right(timeline, at, key=lambda obs: obs.received)
    index = timeline[:until]
    if not index:
        return CircularAgeFeature(review_span_baseline, 'baseline', None, 'no_observation_as_of')
    horizon = at - settings['feature_ttl']
    usable = [item for item in index if horizon < item.sampled <= at]
    if not usable:
        return CircularAgeFeature(review_span_baseline, 'baseline', None, 'expired_observation')
    converted = {item: normalized(item, settings) for item in usable}
    options = [(item, review_span_value) for item, review_span_value in converted.items() if review_span_value is not None]
    if not options:
        return CircularAgeFeature(review_span_baseline, 'baseline', None, 'incompatible_schema')
    return live_feature(options, at, settings)


def live_feature(usable, at, settings):
    from statistics import median

    tolerance = round_tolerance_seconds(settings)
    ordered = sorted(usable, key=lambda item: (item[0].sampled, item[0].received, item[0].origin))
    latest_row = ordered[-1][0]
    # Walk backwards across samples whose gap to the next kept sample is within the
    # tolerance. A pair seconds apart stays in one round even when floor-minute
    # buckets differ; the whole round then supports the median judgment.
    round_items = [ordered[-1]]
    for left, right in zip(reversed(ordered[:-1]), reversed(ordered[1:])):
        if right[0].sampled - left[0].sampled <= tolerance:
            round_items.append(left)
        else:
            break
    round_items = tuple(reversed(round_items))
    amount = round(median(review_span_value for _, review_span_value in round_items), 8)
    evidence = tuple(sorted((manual_row.origin, manual_row.sampled) for manual_row, _ in round_items))
    evidence_keys = tuple(observation_record_key(manual_row.unique_key) for manual_row, _ in round_items)
    return CircularAgeFeature(amount, 'median', at - latest_row.sampled, None,
                   evidence, evidence_keys)


def observation_is_revoked(observation, revoked_index):
    keys, marks = revoked_index or (set(), set())
    if observation_record_key(observation.unique_key) in keys:
        return True
    return ((observation.section_ref, observation.sampled, observation.origin) in marks
            or (observation.section_ref, observation.sampled, None) in marks)


def partition_observations(manual_version, requested, revoked_index=None):
    """Bridge one edition to the current possible items and drop unrelated histories.

    Records withdrawn by the inspection revocation registry are removed so a new
    answer can never build on an invalidated sample.
    """
    circular_candidates = {circular.section_ref: [] for circular in requested}
    for snapshot in manual_version.value or ():
        circular_ref = snapshot['section_ref']
        if circular_ref not in circular_candidates:
            continue
        observation = CircularAgeObservation(**snapshot)
        if observation_is_revoked(observation, revoked_index):
            continue
        circular_candidates[circular_ref].append(observation)
    return circular_candidates


def selection_counts(review_span_signals, settings=None):
    active = {key: review_span_feature for key, review_span_feature in review_span_signals.items() if review_span_feature.reason is None}
    unavailable = [key for key in sorted(review_span_signals) if key not in active]
    report = {'using_registered_review_time': unavailable}
    report['publication_check_minutes'] = {circular_ref: item.value for circular_ref, item in sorted(active.items())}
    report['source_sample_counts'] = {
        key: len(review_span_feature.observations) for key,review_span_feature in active.items()
    }
    alert = review_alert_minutes(settings)
    report['review_alert_minutes'] = alert
    ordered = sorted((round(snapshot.value),key) for key,snapshot in review_span_signals.items())
    report['power_publications_to_recheck'] = [key for delay,key in ordered if delay>=alert]
    first_pass = next((key for delay,key in ordered if delay < alert and key in active),None)
    report['nearest_reviewed_circular'] = first_pass
    if active:
        report['document_checks_with_recent_evidence'] = sum(manual_row.age<=240 for manual_row in active.values())
    return report


def freshness(review_span_signals, horizon):
    updated = []
    near_expiry = []
    unsampled = []
    for reference, measurement in sorted(review_span_signals.items()):
        if measurement.age is None:
            unsampled.append(reference)
            continue
        if measurement.age * 2 >= horizon:
            near_expiry.append(reference)
        else:
            updated.append(reference)
    return {'within_half_ttl': updated, 'older_readings': near_expiry, 'baseline_only': unsampled}
