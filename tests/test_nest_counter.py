import opt_out
from contextlib import closing
import concurrent.futures
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import nest_counter as counter
import installer_update
import server
import io


class CounterTests(unittest.TestCase):
    def test_saved_opt_out_blocks_reports_without_resetting_local_count(self):
        counter.record(self.root, 'a' * 32)
        before = counter.snapshot(self.root)
        for name in ('jobs.bin', 'inventory.bin', 'members.bin'):
            (self.root / name).write_bytes(b'preserve me')
        counter.set_sharing(self.root, False)
        with patch.dict(os.environ, {'EZ_NEST_COUNTER_UPLOADS': '1', 'EZ_NEST_DEV': '0'}):
            self.assertFalse(counter.send_once(self.root, send=lambda _: self.fail('opt-out must stop reports')))
        counter.record(self.root, 'b' * 32)
        self.assertEqual(counter.snapshot(self.root)['completedNests'], 2)
        self.assertEqual(counter.snapshot(self.root)['installationId'], before['installationId'])
        self.assertFalse(counter.sharing_enabled(self.root))
        for name in ('jobs.bin', 'inventory.bin', 'members.bin'):
            self.assertEqual((self.root / name).read_bytes(), b'preserve me')
        counter.set_sharing(self.root, True)
        self.assertTrue(counter.sharing_enabled(self.root))
        self.assertEqual(counter.snapshot(self.root)['completedNests'], 2)

    def test_installer_default_and_corrupt_preference_fail_closed(self):
        with patch.object(counter, 'installation_sharing_default', return_value=False):
            self.assertFalse(counter.sharing_enabled(self.root))
            counter.set_sharing(self.root, True)
            self.assertTrue(counter.sharing_enabled(self.root))
        (self.root / 'counter-sharing.json').write_text('broken')
        self.assertFalse(counter.sharing_enabled(self.root))
        with self.assertRaises(ValueError): counter.set_sharing(self.root, 'false')

    def test_installation_choice_reads_from_frozen_app(self):
        with patch.object(counter.sys, 'frozen', True, create=True), patch.object(counter.sys, 'executable', str(self.root / 'eznest.exe')):
            self.assertTrue(counter.installation_sharing_default())
            (self.root / 'counter-sharing-default').write_text('0')
            self.assertFalse(counter.installation_sharing_default())
            (self.root / 'counter-sharing-default').write_text('garbage')
            self.assertFalse(counter.installation_sharing_default())

    def test_only_authenticated_host_can_change_counter_sharing(self):
        for host, token, expected in ((False, True, 403), (True, False, 403), (True, True, 200)):
            body = b'{"enabled":false}'
            handler = server.Handler.__new__(server.Handler)
            handler.headers = {'Content-Length': str(len(body))}
            handler.rfile = io.BytesIO(body)
            handler.authenticated = lambda: True
            handler.loopback_client = lambda: host
            handler.token_ok = lambda: token
            sent = []
            handler.send = lambda code, payload: sent.append((code, payload))
            with patch.object(server, 'WORK', self.root):
                handler._dispatch_post('/api/nest-counter/sharing', None)
            self.assertEqual(sent[0][0], expected)
            self.assertEqual((self.root / 'counter-sharing.json').exists(), expected == 200)

    def setUp(self):
        self.environment = patch.dict(os.environ, {'EZ_NEST_COUNTER_UPLOADS': ''})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_unique_jobs_and_improvements_across_restarts(self):
        counter.record(self.root, 'a'*32)
        counter.record(self.root, 'a'*32)
        counter.record(self.root, 'b'*32, 'a'*32)
        counter.record(self.root, 'c'*32, 'b'*32)
        identity = counter.snapshot(self.root)['installationId']
        counter.record(self.root, 'd'*32)
        self.assertEqual(counter.snapshot(self.root)['completedNests'], 2)
        self.assertEqual(counter.snapshot(self.root)['installationId'], identity)

    def test_designers_concurrent_updates_do_not_lose_counts(self):
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: counter.record(self.root, f'{i:032x}'), list(range(50))*2))
        self.assertEqual(counter.status(self.root)['completedNests'], 50)

    def test_concurrent_writer_queues_before_opening_database(self):
        counter.record(self.root, 'a'*32)
        started = threading.Event()
        connect = sqlite3.connect
        def immediate_connect(path, **kwargs):
            return connect(path, timeout=0)
        def writer():
            started.set()
            counter.record(self.root, 'b'*32)
        with patch.object(counter.sqlite3, 'connect', side_effect=immediate_connect) as opened:
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                with counter.database(self.root):
                    future = pool.submit(writer)
                    self.assertTrue(started.wait(2))
                    with self.assertRaises(concurrent.futures.TimeoutError):
                        future.result(timeout=0.1)
                    # A competing writer must not open a connection and fail
                    # with SQLITE_BUSY while this transaction owns the lock.
                    self.assertEqual(opened.call_count, 1)
                future.result(timeout=5)
        self.assertEqual(counter.snapshot(self.root)['completedNests'], 2)

    def test_update_and_rollback_preserve_count_jobs_stock_and_identity(self):
        app = self.root/'App'; app.mkdir()
        data = app/'Data'; data.mkdir()
        (app/'version.txt').write_text('old')
        (data/'jobs.bin').write_bytes(b'original jobs')
        (data/'inventory.bin').write_bytes(b'original stock')
        counter.record(data, 'a'*32)
        counter.set_sharing(data, False)
        before = {p.name:p.read_bytes() for p in data.iterdir()}
        installer_update.snapshot_app(app, self.root/'backup')
        payload = self.root/'payload'; payload.mkdir()
        (payload/'version.txt').write_text('new')
        installer_update.replace_app_files(app, payload)
        installer_update.rollback_files(app, self.root/'backup')
        self.assertEqual({p.name:p.read_bytes() for p in data.iterdir()}, before)
        self.assertEqual(counter.status(data)['completedNests'], 1)

    def test_counts_only_payload_retry_receipt_and_offline(self):
        counter.record(self.root, 'a'*32)
        sent = []
        def fail(payload):
            sent.append(payload)
            raise OSError('offline')
        def receive(payload):
            sent.append(payload)
            return {'schema': counter.SCHEMA, 'acceptedNests': payload['completedNests']}
        with patch.dict(os.environ, {'EZ_NEST_DEV':'0', 'EZ_NEST_OUTPUT_UPLOADS':''}):
            with self.assertRaises(OSError): counter.send_once(self.root, send=fail)
            self.assertEqual(counter.snapshot(self.root)['acknowledged'], 0)
            self.assertTrue(counter.send_once(self.root, send=receive))
            self.assertFalse(counter.send_once(self.root, send=receive))
        self.assertEqual(sent[0], sent[1])
        self.assertEqual(set(sent[0]), {'schema','installationId','completedNests'})
        self.assertNotIn('a'*32, json.dumps(sent))

    def test_existing_explicit_privacy_choice_and_update_pause(self):
        counter.record(self.root, 'a'*32)
        def forbidden(_): self.fail('must not transmit')
        with patch.dict(os.environ, {'EZ_NEST_DEV':'0', 'EZ_NEST_OUTPUT_UPLOADS':'0'}):
            self.assertFalse(counter.send_once(self.root, send=forbidden))
        with patch.dict(os.environ, {'EZ_NEST_DEV':'0', 'EZ_NEST_OUTPUT_UPLOADS':''}):
            self.assertFalse(counter.send_once(self.root, send=forbidden, paused=lambda:True))
            with closing(sqlite3.connect(self.root/'telemetry.sqlite3')) as db, db:
                db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)')
                db.execute('INSERT INTO metadata VALUES(?,?)', ('output_consent', json.dumps({'revision':1,'enabled':False})))
            self.assertFalse(counter.send_once(self.root, send=forbidden))

    def test_bad_receipt_does_not_drop_pending_count(self):
        counter.record(self.root, 'a'*32)
        with patch.object(counter, 'reporting_allowed', return_value=True):
            for bad in ({}, {'schema':counter.SCHEMA,'acceptedNests':True}, {'schema':counter.SCHEMA,'acceptedNests':0}):
                with self.assertRaises(ValueError): counter.send_once(self.root, send=lambda _:bad)
        self.assertEqual(counter.snapshot(self.root)['acknowledged'], 0)

    def test_count_permission_is_separate_from_output_activity(self):
        with patch.dict(os.environ, {'EZ_NEST_DEV':'0', 'EZ_NEST_OUTPUT_UPLOADS':'0', 'EZ_NEST_COUNTER_UPLOADS':'1'}):
            self.assertTrue(counter.reporting_allowed(self.root))
            self.assertEqual(os.environ['EZ_NEST_OUTPUT_UPLOADS'], '0')
            with patch.dict(os.environ, {'EZ_NEST_DEV':'1'}):
                self.assertFalse(counter.reporting_allowed(self.root))
        with patch.dict(os.environ, {'EZ_NEST_DEV':'0', 'EZ_NEST_COUNTER_UPLOADS':'0'}):
            self.assertFalse(counter.reporting_allowed(self.root))

    def test_local_default_still_respects_a_saved_privacy_choice(self):
        with patch.dict(os.environ, {'EZ_NEST_DEV':'0', 'EZ_NEST_OUTPUT_UPLOADS':'0', 'EZ_NEST_COUNTER_UPLOADS':'local-default'}):
            self.assertTrue(counter.reporting_allowed(self.root))
            with closing(sqlite3.connect(self.root/'telemetry.sqlite3')) as db, db:
                db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)')
                db.execute('INSERT INTO metadata VALUES(?,?)', ('output_consent', json.dumps({'revision':1,'enabled':False})))
            self.assertFalse(counter.reporting_allowed(self.root))

    def test_long_offline_backlog_drains_in_bounded_cumulative_reports(self):
        with counter.database(self.root) as db:
            db.executemany('INSERT INTO completions VALUES(?,?)', [(f'{i:032x}', f'{i:032x}') for i in range(1200)])
        sent=[]
        def receive(payload):
            sent.append(payload['completedNests'])
            return {'schema':counter.SCHEMA,'acceptedNests':payload['completedNests']}
        with patch.object(counter,'reporting_allowed',return_value=True):
            for _ in range(4):counter.send_once(self.root,send=receive)
        self.assertEqual(sent,[500,1000,1200])
        self.assertEqual(counter.snapshot(self.root)['completedNests'],1200)

    def test_default_reports_without_account_and_does_not_create_telemetry_storage(self):
        with patch.dict(os.environ,{'EZ_NEST_DEV':'0','EZ_NEST_OUTPUT_UPLOADS':''}):
            self.assertTrue(counter.reporting_allowed(self.root))
        self.assertFalse((self.root/'telemetry.sqlite3').exists())

    def test_finish_search_only_counts_success_and_failure_does_not_break_layout(self):
        state = {'id':'a'*32, 'job':{}, 'status':'running'}
        with patch.object(server, 'WORK', self.root), patch.object(server, 'job_state', return_value=state), patch.object(server, 'persist_state'), patch.object(server, 'record_telemetry'):
            server.finish_search({'ok':False,'error':'failed'})
            self.assertEqual(counter.status(self.root)['completedNests'], 0)
            server.finish_search({'ok':True,'result':{'usedLength':100}})
            self.assertEqual(counter.status(self.root)['completedNests'], 1)
            with patch.object(counter, 'record', side_effect=OSError('disk full')):
                server.finish_search({'ok':True,'result':{'usedLength':100}})
            self.assertEqual(state['status'], 'ready')


if __name__ == '__main__': unittest.main()
