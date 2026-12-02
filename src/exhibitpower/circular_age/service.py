from ..storage import Problem
from .history import freshness, partition_observations, reconcile, select, selection_counts
from .revocations import read_revocation, split_feed_rows, withdrawal_rows


class CircularAgeObservations:
    def __init__(self, settings):
        self.settings = settings

    def append(self, manual_transaction, application_quote_form):
        latest = manual_transaction.edition('observations')
        supplied_rows = application_quote_form.get('rows')
        marked_withdrawals = ()
        if isinstance(supplied_rows, list):
            observation_rows, marked_withdrawals = split_feed_rows(supplied_rows)
            feed_rows = observation_rows
        else:
            feed_rows = supplied_rows
        manual_rows, application_quote_rejects = reconcile(latest.value or (), feed_rows or [])
        actual = manual_transaction.append('observations', application_quote_form.get('expected_generation'), application_quote_form.get('effective_at'), manual_rows)
        report = {'edition': actual.marker, 'stored': len(manual_rows), 'rejected': application_quote_rejects}
        default_at = application_quote_form.get('effective_at') or 0
        withdrawals = list(withdrawal_rows(application_quote_form)) if application_quote_form.get('withdrawals') is not None else []
        withdrawals.extend(marked_withdrawals)
        if withdrawals:
            report['revocations'] = self.register_revocations(manual_transaction, withdrawals, default_at)
        return report

    def revoke(self, manual_transaction, application_quote_form):
        default_at = application_quote_form.get('effective_at') or 0
        return self.register_revocations(manual_transaction, withdrawal_rows(application_quote_form), default_at)

    # Descriptive alias for callers that name the operation after the record.
    def withdraw(self, manual_transaction, application_quote_form):
        return self.revoke(manual_transaction, application_quote_form)

    def register_revocations(self, manual_transaction, rows, default_revoked_at=0):
        revoked = []
        rejected = []
        inserted = 0
        duplicates = 0
        for line, raw in enumerate(rows, 1):
            try:
                withdrawal = read_revocation(raw, default_revoked_at)
            except Problem as error:
                rejected.append({'row': line, 'reason': error.code})
                continue
            created = manual_transaction.revoke_observation(**withdrawal)
            inserted += int(created)
            duplicates += int(not created)
            revoked.append({'identifier': withdrawal['journal_ref'], 'sampled': withdrawal['sampled'],
                            'origin': withdrawal['origin'], 'reason': withdrawal['reason'],
                            'sample_key': withdrawal['sample_key']})
        return {'revoked': revoked, 'inserted': inserted, 'duplicates': duplicates,
                'rejected': rejected, 'stored': len(manual_transaction.observation_revocations())}

    def at(self, manual_transaction, circular_entries, as_of):
        reading = manual_transaction.edition('observations', at=as_of)
        revoked_index = manual_transaction.revoked_observation_index(at=as_of)
        sources = partition_observations(reading, circular_entries, revoked_index)
        def evaluate(circular):
            return circular.section_ref,select(sources[circular.section_ref],as_of,circular.recorded_review_minutes,self.settings)

        return reading.marker,dict(map(evaluate,circular_entries))
