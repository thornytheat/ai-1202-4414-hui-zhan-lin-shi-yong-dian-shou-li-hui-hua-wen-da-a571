"""Inspection record (巡检样本) withdrawal handling.

A withdrawal invalidates one or more observation samples. The registry is kept
outside the versioned observation editions so that revoking one inspection
record only refuses receipts whose answer actually depended on it; receipts
bound to unrelated evidence keep reading normally.
"""

from ..storage import Problem, as_object, encoded, key, many, whole
from .contracts import LABEL, CircularAgeObservation
from .history import observation_record_key

WITHDRAWAL_MARKERS = ('operation', 'withdrawn', 'revoked', 'status')
WITHDRAW_OPERATION = 'withdraw'


def is_withdrawal_row(raw):
    if not isinstance(raw, dict):
        return False
    if raw.get('operation') == WITHDRAW_OPERATION:
        return True
    if raw.get('withdrawn') is True or raw.get('revoked') is True:
        return True
    return raw.get('status') in ('withdrawn', 'revoked', 'invalidated')


def read_revocation(raw, default_revoked_at=0):
    """Parse one withdrawal request into registry columns.

    Accepts either a full observation row (the same row shape as
    ``observations.rows``, optionally carrying a withdrawal marker), a complete
    identity ``{identifier, sampled, received, schema, origin}`` without the
    metric field, or a compact identity ``{identifier, sampled, origin?}``.
    Missing ``origin`` is a wildcard over observers at that sample time.
    """
    row = as_object(raw, 'inspection withdrawal')
    reason = key(row.get('reason', 'observation_withdrawn'), 'reason', 200)
    revoked_at = whole(row.get('revoked_at', row.get('effective_at', default_revoked_at)),
                       'revoked_at', low=0)
    identifier = key(row.get('identifier'), 'identifier')
    sampled = whole(row.get('sampled'), 'sampled')

    if row.get('field') == LABEL:
        observation = CircularAgeObservation.read(row)
        return {
            'sample_key': observation_record_key(observation.unique_key),
            'journal_ref': observation.section_ref,
            'sampled': observation.sampled,
            'origin': observation.origin,
            'reason': reason,
            'revoked_at': revoked_at,
            'detail': {'identifier': observation.section_ref, 'sampled': observation.sampled,
                       'received': observation.received, 'schema': observation.schema,
                       'origin': observation.origin, 'reason': reason},
        }

    origin_supplied = row.get('origin') is not None and bool(str(row.get('origin')).strip())
    if 'received' in row and 'schema' in row and origin_supplied:
        received = whole(row['received'], 'received')
        schema = whole(row['schema'], 'schema', 1, 100)
        origin = key(row['origin'], 'origin')
        if received < sampled:
            raise Problem('observation_clock_order', 'received before sampling')
        identity = (identifier, sampled, received, schema, origin)
        return {
            'sample_key': observation_record_key(identity),
            'journal_ref': identifier,
            'sampled': sampled,
            'origin': origin,
            'reason': reason,
            'revoked_at': revoked_at,
            'detail': {'identifier': identifier, 'sampled': sampled, 'received': received,
                       'schema': schema, 'origin': origin, 'reason': reason},
        }

    origin = key(row['origin'], 'origin') if origin_supplied else None
    return {
        'sample_key': 'observation-soft:' + encoded([identifier, sampled, origin]),
        'journal_ref': identifier,
        'sampled': sampled,
        'origin': origin,
        'reason': reason,
        'revoked_at': revoked_at,
        'detail': {'identifier': identifier, 'sampled': sampled, 'origin': origin, 'reason': reason},
    }


def withdrawal_rows(form):
    """Extract withdrawal specs from the supported payload shapes."""
    if not isinstance(form, dict):
        raise Problem('object_required', 'withdrawal document must be an object')
    if 'withdrawals' in form and form['withdrawals'] is not None:
        return many(form['withdrawals'], 'withdrawals')
    rows = form.get('rows')
    if rows is None:
        return ()
    return many(rows, 'rows')


def split_feed_rows(rows):
    """Separate withdrawal-marked rows from ordinary observation rows."""
    observation_rows = []
    withdrawal_rows = []
    for row in rows:
        if is_withdrawal_row(row):
            withdrawal_rows.append(row)
        else:
            observation_rows.append(row)
    return observation_rows, withdrawal_rows
