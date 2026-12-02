"""Task regression suite: cross-minute inspection rounds, late samples,
receipt immutability, inspection-record withdrawal read-back, and
per-item confirmability guidance."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from exhibitpower.circular_age.contracts import CircularAgeFeature
from exhibitpower.document_lookup.contracts import DocumentLookupMatch
from exhibitpower.desk import PowerDesk
from exhibitpower.fixtures import load_scenario, load_settings, stage_initial
from exhibitpower.paragraph_answer.contracts import ParagraphAnswerCandidate
from exhibitpower.paragraph_answer.confirmation import build_confirmation
from exhibitpower.server import Service
from exhibitpower.service_circulars.contracts import ServiceCircularsEntry
from exhibitpower.storage import Problem

T = 1780000400
MINUTE_EDGE = 1780000260  # exact multiple of 60 inside the scenario timeline


def quote_item(answer, identifier):
    return next(item for item in answer['application_quotes'] if item['identifier'] == identifier)


def http_ask(site, route, body=None, token=None):
    headers = {}
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode('utf-8')
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(site + route, data=data, headers=headers)
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


class DeskFixture(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'review.sqlite3'
        self.settings = load_settings()
        self.now = T
        self.desk = PowerDesk(self.path, self.settings, lambda: self.now)
        self.sample = load_scenario()
        self.assertTrue(stage_initial(self.desk, self.sample))

    def west_query(self, request_id='west-only'):
        return {'request_id': request_id, 'subject': 'sample-reader', 'text': '押金单',
                'at': T, 'amount': 1, 'load_kw': 10.0, 'limit': 4}

    def append_observations(self, rows, expected=1, effective=1780000300):
        return self.desk.manage('observations', {'expected_generation': expected,
                                               'effective_at': effective, 'rows': rows})

    def north_full_withdrawal(self, **overrides):
        row = {'identifier': 'power-north', 'field': 'verified_minutes', 'sampled': 1780000240,
               'received': 1780000265, 'schema': 2, 'unit': 'min', 'value': 30.0,
               'origin': 'registered', 'reason': 'inspection_record_withdrawn'}
        row.update(overrides)
        return {'effective_at': 1780000350, 'withdrawals': [row]}


class TestCrossMinuteInspectionRound(DeskFixture):
    def pair_rows(self, first_value=10.0, second_value=20.0,
                  first_origin='inspector-east', second_origin='inspector-west'):
        return [
            {'identifier': 'power-north', 'field': 'verified_minutes',
             'sampled': MINUTE_EDGE - 2, 'received': MINUTE_EDGE + 18,
             'schema': 2, 'unit': 'min', 'value': first_value, 'origin': first_origin},
            {'identifier': 'power-north', 'field': 'verified_minutes',
             'sampled': MINUTE_EDGE + 1, 'received': MINUTE_EDGE + 21,
             'schema': 2, 'unit': 'min', 'value': second_value, 'origin': second_origin},
        ]

    def test_two_checks_seconds_apart_crossing_minute_jointly_support(self):
        # The pair straddles 1780000260 (a whole-minute boundary) with a 3s gap.
        self.append_observations(self.pair_rows())
        answer = self.desk.search(self.sample['query'], 'reader')
        north = quote_item(answer, 'power-north')
        self.assertEqual(north['signals']['value'], 15.0)  # median(10, 20)
        traces = {(pair[0], pair[1]) for pair in north['signals']['observations']}
        self.assertIn(('inspector-east', MINUTE_EDGE - 2), traces)
        self.assertIn(('inspector-west', MINUTE_EDGE + 1), traces)
        self.assertEqual(len(north['signals']['observations']), 2)
        self.assertEqual(len(north['signals']['evidence_keys']), 2)
        counts = answer['details']['signal_summary']['source_sample_counts']
        self.assertEqual(counts['power-north'], 2)
        self.assertTrue(north['confirmable'])
        self.assertEqual(north['confirmation']['status'], 'confirmed')

    def test_same_observer_cross_minute_pair_both_count(self):
        rows = self.pair_rows(first_value=12.0, second_value=18.0,
                              first_origin='registered', second_origin='registered')
        self.append_observations(rows)
        answer = self.desk.search(self.sample['query'], 'reader')
        north = quote_item(answer, 'power-north')
        self.assertEqual(north['signals']['value'], 15.0)  # median(12, 18)
        self.assertEqual(len(north['signals']['observations']), 2)

    def test_tolerance_window_comes_from_settings(self):
        # A gap wider than measurement_tolerance is a different inspection round.
        rows = [
            {'identifier': 'power-west', 'field': 'verified_minutes',
             'sampled': MINUTE_EDGE - 60, 'received': MINUTE_EDGE - 40,
             'schema': 2, 'unit': 'min', 'value': 1.0, 'origin': 'old-post'},
            {'identifier': 'power-west', 'field': 'verified_minutes',
             'sampled': MINUTE_EDGE + 1, 'received': MINUTE_EDGE + 21,
             'schema': 2, 'unit': 'min', 'value': 9.0, 'origin': 'new-post'},
        ]
        self.append_observations(rows)
        answer = self.desk.search(self.sample['query'], 'reader')
        west = quote_item(answer, 'power-west')
        self.assertEqual(west['signals']['value'], 9.0)
        self.assertEqual([pair[0] for pair in west['signals']['observations']], ['new-post'])


class TestLateSamplesAndReceiptRetry(DeskFixture):
    def test_exact_same_order_retry_returns_issued_receipt_without_overwrite(self):
        first = self.desk.search(self.sample['query'], 'reader')
        second = self.desk.search(self.sample['query'], 'reader')
        self.assertEqual(first, second)
        reread = self.desk.receipt('reader', 'first-look')
        self.assertEqual(reread, first)
        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)

    def test_late_inspection_sample_feeds_a_new_answer(self):
        first = self.desk.search(self.sample['query'], 'reader')
        self.assertEqual(quote_item(first, 'power-west')['signals']['value'], 22.0)

        late = [{
            'identifier': 'power-west', 'field': 'verified_minutes',
            'sampled': T - 20, 'received': T + 30,  # sampled early, delivered late
            'schema': 2, 'unit': 'min', 'value': 7.0, 'origin': 'late-post'}]
        self.append_observations(late, effective=1780000410)

        self.now = T + 31
        new_answer = self.desk.search(
            dict(self.sample['query'], request_id='late-answer', at=T + 31), 'reader')
        west = quote_item(new_answer, 'power-west')
        self.assertEqual(west['signals']['value'], 7.0)
        self.assertIn(('late-post', T - 20),
                      {(pair[0], pair[1]) for pair in west['signals']['observations']})

        # The issued first-look receipt is never rewritten by later feeds/retries.
        with self.desk.ledger.transaction() as tx:
            raw = tx.sql.execute("SELECT result FROM receipts WHERE request_id='first-look'").fetchone()[0]
            stored = json.loads(raw)
            self.assertEqual(quote_item(stored, 'power-west')['signals']['value'], 22.0)
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 2)

        # Retrying the old order after the upstream observation edition changed is
        # rejected by the edition binding (TRAP-54) and still cannot overwrite.
        with self.assertRaises(Problem) as error:
            self.desk.search(self.sample['query'], 'reader')
        self.assertEqual(error.exception.code, 'edition_changed')
        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 2)


class TestWithdrawalReadback(DeskFixture):
    def test_dependent_receipt_refused_other_receipts_normal(self):
        first = self.desk.search(self.sample['query'], 'reader')
        self.assertEqual([q['identifier'] for q in first['application_quotes']],
                         ['power-north', 'power-west'])
        west_only = self.desk.search(self.west_query(), 'reader')
        self.assertEqual([q['identifier'] for q in west_only['application_quotes']], ['power-west'])

        report = self.desk.manage('observation_withdraw', self.north_full_withdrawal())
        self.assertEqual(report['inserted'], 1)
        self.assertEqual(report['rejected'], [])

        with self.assertRaises(Problem) as raised:
            self.desk.receipt('reader', 'first-look')
        self.assertEqual(raised.exception.code, 'observation_withdrawn')
        self.assertEqual(raised.exception.status, 409)
        self.assertIn('power-north', str(raised.exception))

        unaffected = self.desk.receipt('reader', 'west-only')
        self.assertEqual(unaffected, west_only)

        with self.desk.ledger.transaction() as tx:
            self.assertEqual(tx.sql.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 2)
            raw = tx.sql.execute("SELECT result FROM receipts WHERE request_id='first-look'").fetchone()[0]
            self.assertIn('power-north', raw)

    def test_withdrawal_is_idempotent_and_repeat_readback_stays_refused(self):
        self.desk.search(self.sample['query'], 'reader')
        payload = self.north_full_withdrawal()
        once = self.desk.manage('observation_withdraw', payload)
        twice = self.desk.manage('observation_withdraw', payload)
        self.assertEqual(once['inserted'], 1)
        self.assertEqual(twice['inserted'], 0)
        self.assertEqual(twice['duplicates'], 1)
        for _ in range(2):
            with self.assertRaises(Problem) as raised:
                self.desk.receipt('reader', 'first-look')
            self.assertEqual(raised.exception.code, 'observation_withdrawn')

    def test_compact_identity_with_origin_matches_trace_pair(self):
        self.desk.search(self.sample['query'], 'reader')
        compact = {'effective_at': 1780000350,
                   'withdrawals': [{'identifier': 'power-north', 'sampled': 1780000240,
                                    'origin': 'registered', 'reason': 'compact-recall'}]}
        self.desk.manage('observation_revoke', compact)
        with self.assertRaises(Problem) as raised:
            self.desk.receipt('reader', 'first-look')
        self.assertEqual(raised.exception.code, 'observation_withdrawn')

    def test_embedded_withdrawals_in_observations_feed_are_registered(self):
        self.desk.search(self.sample['query'], 'reader')
        payload = {'expected_generation': 1, 'effective_at': 1780000320,
                   'withdrawals': [{'identifier': 'power-west', 'sampled': 1780000240,
                                    'origin': 'registered'}]}
        report = self.desk.manage('observations', payload)
        self.assertEqual(report['revocations']['inserted'], 1)
        # A new decision at the scenario time must not build on the withdrawn sample.
        answer = self.desk.search(dict(self.sample['query'], request_id='after-embedded'), 'reader')
        west = quote_item(answer, 'power-west')
        self.assertEqual(west['signals']['reason'], 'no_observation_as_of')
        self.assertFalse(west['confirmable'])
        north = quote_item(answer, 'power-north')
        self.assertEqual(north['signals']['value'], 30.0)

    def test_new_answer_after_withdrawal_does_not_use_invalidated_sample(self):
        self.desk.manage('observation_withdraw', self.north_full_withdrawal())
        answer = self.desk.search(dict(self.sample['query'], request_id='post-revoke'), 'reader')
        north = quote_item(answer, 'power-north')
        self.assertEqual(north['signals']['reason'], 'no_observation_as_of')
        self.assertEqual(north['signals']['value'], 44.0)  # catalog fallback
        self.assertFalse(north['confirmable'])
        self.assertEqual(north['confirmation']['status'], 'no_recent_inspection')
        west = quote_item(answer, 'power-west')
        self.assertTrue(west['confirmable'])


class TestConfirmableItemsAndGuidance(DeskFixture):
    def test_over_alert_circular_is_flagged_but_kept_as_evidence_with_guidance(self):
        answer = self.desk.search(self.sample['query'], 'reader')
        north = quote_item(answer, 'power-north')
        west = quote_item(answer, 'power-west')

        self.assertFalse(north['confirmable'])
        self.assertEqual(north['confirmation']['status'], 'review_alert_exceeded')
        self.assertEqual(north['confirmation']['observed_minutes'], 30.0)
        self.assertEqual(north['confirmation']['alert_threshold_minutes'], 25.0)
        self.assertEqual(north['confirmation']['action'], 'recheck_before_apply')
        self.assertIn('警戒', north['guidance'])
        self.assertIn('过期', north['guidance'])
        # The verbatim span stays available as traceable evidence.
        citation_ids = {span['identifier'] for span in answer['details']['citations']}
        self.assertIn('power-north', citation_ids)
        self.assertTrue(north['guidance'])

        self.assertTrue(west['confirmable'])
        self.assertEqual(west['confirmation']['status'], 'confirmed')
        self.assertEqual(west['confirmation']['action'], 'apply_per_circular')
        self.assertIn('照此办理', west['guidance'])
        self.assertIn('临电开户押金单以场馆受理登记为凭', west['guidance'])

        self.assertEqual(answer['confirmation']['confirmable_items'], ['power-west'])
        self.assertEqual([item['identifier'] for item in answer['confirmation']['unconfirmed_items']],
                         ['power-north'])
        self.assertEqual(answer['details']['confirmation']['confirmable_items'], ['power-west'])
        self.assertEqual(answer['selection']['confirmable_items'], ['power-west'])
        self.assertEqual(answer['selection']['review_pending_items'], ['power-north'])
        self.assertEqual(answer['selection']['confirmable_count'], 1)
        self.assertEqual(answer['selection']['review_pending_count'], 1)
        self.assertEqual(answer['details']['signal_summary']['power_publications_to_recheck'],
                         ['power-north'])

    def test_expired_observations_fallback_is_not_confirmable(self):
        self.now = 1780000741  # latest sample 1780000240 + feature_ttl 500 + 1
        answer = self.desk.search(dict(self.sample['query'], request_id='ttl-baseline', at=self.now), 'reader')
        self.assertEqual(answer['confirmation']['confirmable_items'], [])
        for identifier in ('power-north', 'power-west'):
            item = quote_item(answer, identifier)
            self.assertFalse(item['confirmable'])
            self.assertEqual(item['confirmation']['status'], 'inspection_ttl_expired')
            self.assertIn('复看', item['guidance'])

    def test_alert_threshold_is_settings_driven(self):
        entry = ServiceCircularsEntry.read(self.sample['catalog']['changes'][0])
        feature = CircularAgeFeature(29.0, 'median', 160, None, (('registered', 1780000240),), ('k',))
        candidate = ParagraphAnswerCandidate(entry, DocumentLookupMatch('power-north', (), 0.1, 0.9), feature)
        view = SimpleNamespace(demand=SimpleNamespace(recognised_load_kw=10.0))
        confirmed = build_confirmation(candidate, view, {'review_alert_minutes': 30},
                                       quote='临电开户需填报展位号与额定功率。')
        self.assertTrue(confirmed['confirmable'])
        self.assertEqual(confirmed['status'], 'confirmed')
        alerted = build_confirmation(candidate, view, {'review_alert_minutes': 29}, quote='x')
        self.assertFalse(alerted['confirmable'])
        self.assertEqual(alerted['status'], 'review_alert_exceeded')


class TestWithdrawalHttpReadback(DeskFixture):
    def test_http_receipt_endpoint_and_same_order_retry(self):
        with Service(('127.0.0.1', 0), self.desk, 'operator-secret',
                     {'staff': 'reader-secret'}) as service:
            thread = Thread(target=service.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            try:
                site = 'http://127.0.0.1:' + str(service.server_port)
                status, ordinary = http_ask(site, '/api/power', self.sample['query'])
                self.assertEqual(status, 200)
                self.assertEqual(ordinary['outcome'], 'cited')
                status, west = http_ask(site, '/api/power', self.west_query('west-http'))
                self.assertEqual(status, 200)

                status, report = http_ask(site, '/api/admin/observation_withdraw',
                                          self.north_full_withdrawal(), token='operator-secret')
                self.assertEqual(status, 200)
                self.assertEqual(report['inserted'], 1)

                status, body = http_ask(site, '/api/power/receipt?request_id=first-look')
                self.assertEqual(status, 409)
                self.assertEqual(body['error'], 'observation_withdrawn')

                status, body = http_ask(site, '/api/power/receipt?request_id=west-http')
                self.assertEqual(status, 200)
                self.assertEqual([q['identifier'] for q in body['application_quotes']], ['power-west'])

                # A same-order POST retry is refused by the dependency check too,
                # and the issued receipt remains the only stored row for the order.
                status, body = http_ask(site, '/api/power', self.sample['query'])
                self.assertEqual(status, 409)
                self.assertEqual(body['error'], 'observation_withdrawn')
            finally:
                service.shutdown()
                thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
