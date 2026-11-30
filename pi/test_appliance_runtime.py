import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from appliance_runtime import ThreadDatabase, SeenCatalog, committed_ids, UploadPolicy
from inventory_catalog import InventoryCatalog
from retained_agent import configuration, publish_latest, transfer_once, connection_reuse, configured_chunk_bytes
from unittest.mock import patch


class RuntimeTests(unittest.TestCase):
    def test_additive_committed_ids_are_stable_and_preserve_historical_columns(self):
        db = sqlite3.connect(':memory:')
        db.executescript("create table versions(path text,n int,sha256 text,status text,attempts int,primary key(path,n)); insert into versions values('old.pdf',1,'unchanged','verified',3)")
        before = db.execute('select * from versions').fetchone()
        committed_ids(db)
        capture = db.execute('select capture_id from versions').fetchone()[0]
        committed_ids(db)
        self.assertEqual(db.execute('select path,n,sha256,status,attempts from versions').fetchone(), before)
        self.assertEqual(db.execute('select capture_id from versions').fetchone()[0], capture)
        db.close()

    def test_blocked_network_worker_does_not_hold_capture_database_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            db = ThreadDatabase(str(Path(folder)/'state.db'))
            db.execute('create table versions(path text)'); db.commit()
            started, release = threading.Event(), threading.Event()
            errors = []
            def network():
                try:
                    self.assertEqual(db.execute('select count(*) from versions').fetchone()[0], 0)
                    started.set(); release.wait(3)
                except Exception as error: errors.append(error)
                finally: db.close()
            worker = threading.Thread(target=network); worker.start()
            try:
                self.assertTrue(started.wait(2))
                db.execute("insert into versions values('captured while network waits')"); db.commit()
                self.assertEqual(db.execute('select count(*) from versions').fetchone()[0], 1)
            finally:
                release.set(); worker.join(3); db.close()
            self.assertFalse(worker.is_alive()); self.assertEqual(errors, [])

    def test_off_persists_before_ack_and_old_revisions_cannot_reenable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'policy.json'; p = UploadPolicy(path)
            p.acknowledge_idle(); self.assertTrue(p.allowed())
            p.request(False, 2)
            q = UploadPolicy(path)
            self.assertFalse(q.allowed())
            self.assertNotEqual(q.snapshot()['applied_revision'], 2)
            q.request(True, 1); self.assertFalse(q.allowed())
            with self.assertRaises(ValueError): q.request(True, 2)
            q.acknowledge_idle(); self.assertEqual(q.snapshot()['applied_revision'], 2)
            before = path.stat().st_ino
            q.acknowledge_idle(); self.assertEqual(path.stat().st_ino, before)
            q.request(True, 3); q.acknowledge_idle(); self.assertTrue(q.allowed())

    def test_unconfigured_or_invalid_policy_never_allows_uploads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'policy.json'
            p = UploadPolicy(path, default=False, configured=False)
            p.request(True, 1); p.acknowledge_idle()
            self.assertFalse(p.allowed()); self.assertIsNone(p.snapshot()['applied_revision'])
            self.assertEqual(p.snapshot()['error'], 'cloud_unconfigured')
            path.write_text('{broken')
            self.assertFalse(UploadPolicy(path).allowed())

    def test_disk_observations_prune_removed_inventory_without_touching_history(self):
        db = sqlite3.connect(':memory:'); seen = SeenCatalog(db)
        seen.begin_scan()
        for n in range(1505): seen[str(n)] = (n, 1, 2, 3)
        seen.finish_scan(True)
        seen.begin_scan(); self.assertEqual(seen.get('1504'), (1504, 1, 2, 3))
        seen.finish_scan(True)
        self.assertEqual(list(seen.items()), [('1504', (1504, 1, 2, 3))])
        db.close()

    def test_remote_access_is_disabled_without_explicit_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder)/'config'; cfg.write_text('[cloudstick]\n')
            self.assertIsNone(configuration(cfg))
            cfg.write_text('[cloudstick]\nremote_downloads_enabled=yes\nremote_access_origin=http://insecure.example\ndownload_relay_origin=https://relay.example\ndevice_key=csk_'+'a'*48+'\n')
            with self.assertRaises(ValueError): configuration(cfg)

    def test_publisher_copies_metadata_and_throttles_unchanged_snapshots(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); runtime = root/'runtime'; runtime.mkdir()
            catalog = InventoryCatalog(root/'inventory.db')
            catalog.begin(); catalog.add('folder/a.pdf', settled=True, captured_n=1); catalog.finish(); catalog.close()
            with patch.object(InventoryCatalog, 'publish') as send:
                previous = publish_latest('https://api.example', 'device', 'synthetic-key', now=1, state=root, runtime=runtime)
                second = publish_latest('https://api.example', 'device', 'synthetic-key', previous, now=2, state=root, runtime=runtime)
                self.assertEqual(second, previous); self.assertEqual(send.call_count, 1)
                publish_latest('https://api.example', 'device', 'synthetic-key', previous, now=302, state=root, runtime=runtime)
                self.assertEqual(send.call_count, 2)
            self.assertEqual(list(runtime.iterdir()), [])

    def test_qualification_publisher_never_commits_an_in_progress_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); runtime = root/'runtime'; runtime.mkdir()
            catalog = InventoryCatalog(root/'inventory.db')
            committed = catalog.begin()
            catalog.add('qualification/a.pdf', settled=True, captured_n=1)
            catalog.add('unrelated/private.pdf')
            catalog.finish()
            pending = catalog.begin()
            catalog.add('qualification/partial.pdf')
            # A large scan commits batches before finish(); the header remains NULL.
            catalog.db.commit()
            published = []
            def send(copy, generation, *_):
                paths = [entry['path'] for page in copy.pages(generation) for entry in page]
                published.append((generation, paths))
                self.assertIsNone(copy.db.execute(
                    'select complete from snapshots where id=?', (pending,)).fetchone()[0])
            try:
                with patch.object(InventoryCatalog, 'publish', send):
                    publish_latest('https://api.example', 'device', 'synthetic-key',
                                   state=root, runtime=runtime, prefix='qualification')
                self.assertEqual(published, [(committed, ['qualification', 'qualification/a.pdf'])])
                self.assertIsNone(catalog.db.execute(
                    'select complete from snapshots where id=?', (pending,)).fetchone()[0])
            finally:
                catalog.close()
            self.assertEqual(list(runtime.iterdir()), [])

    def test_sidecar_never_reuses_a_stale_success_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root/'producer.json').write_text('{"result":"response-served"}')
            def runner(args, **kwargs):
                self.assertIn('--appliance', args); self.assertIn('--single-claim', args)
                self.assertNotIn('synthetic-key', args)
                self.assertFalse((root/'producer.json').exists())
                (root/'producer.json').write_text('{"result":"idle"}')
            result = transfer_once('https://api.example', 'https://relay.example', 'device', 'synthetic-key',
                                   state=root, runtime=root, run=runner)
            self.assertEqual(result['result'], 'idle')

    def test_connection_reuse_defaults_off_and_invalid_setting_cannot_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'config'
            for contents, expected in (('[cloudstick]\n', False),
                    ('[cloudstick]\nremote_download_connection_reuse=false\n', False),
                    ('[cloudstick]\nremote_download_connection_reuse=true\n', True)):
                config.write_text(contents)
                self.assertIs(connection_reuse(config), expected)
            config.write_text('[cloudstick]\nremote_download_connection_reuse=unknown\n')
            with self.assertRaises(ValueError):
                connection_reuse(config)
            with patch('retained_agent.subprocess.run') as runner:
                with self.assertRaises(ValueError):
                    transfer_once('https://api.example', 'https://relay.example', 'device',
                                  'synthetic-key', reuse_connections='true', run=runner)
                runner.assert_not_called()

    def test_connection_reuse_only_adds_explicit_producer_flag_and_retains_identity_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for enabled in (False, True):
                def runner(args, **kwargs):
                    self.assertEqual('--reuse-connections' in args, enabled)
                    self.assertNotIn('synthetic-key', args)
                    self.assertEqual(kwargs['env']['CLOUDSTICK_DEVICE_KEY'], 'synthetic-key')
                    self.assertEqual(kwargs['timeout'], 930)
                    self.assertIn('--appliance', args)
                    (root / 'producer.json').write_text('{"result":"idle"}')
                transfer_once('https://api.example', 'https://relay.example', 'device', 'synthetic-key',
                              state=root, runtime=root, run=runner, reuse_connections=enabled)

    def test_comparison_lease_expires_at_point_of_use_even_without_observer_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'config'
            config.write_text('[cloudstick]\nremote_download_connection_reuse=until:2000000000\n')
            for now, expected in ((1999999940, True), (2000000000, False),
                                  (2000000240, False), (1999999600, False)):
                with patch('retained_agent.time.time', return_value=now):
                    self.assertIs(connection_reuse(config), expected)

    def test_malformed_comparison_lease_refuses_before_a_transfer_can_start(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'config'
            for value in ('until:bad', 'until:123', 'until:2000000000extra'):
                config.write_text('[cloudstick]\nremote_download_connection_reuse=' + value + '\n')
                with self.assertRaises(ValueError):connection_reuse(config)

    def test_configured_chunk_cap_and_expiring_comparison_fall_back_safely(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'config'
            config.write_text('[cloudstick]\n')
            self.assertEqual(configured_chunk_bytes(config), 65536)
            for size in (65536, 131072, 262144, 524288):
                config.write_text('[cloudstick]\nremote_download_chunk_bytes=' + str(size) + '\n')
                self.assertEqual(configured_chunk_bytes(config), size)
            config.write_text('[cloudstick]\nremote_download_chunk_bytes=until:2000000000:131072\n')
            for now, size in ((1999999940, 131072), (2000000000, 65536), (1999999600, 65536)):
                with patch('retained_agent.time.time', return_value=now):
                    self.assertEqual(configured_chunk_bytes(config), size)
            for value in ('1048576', 'true', 'until:bad:131072', 'until:2000000000:1048576'):
                config.write_text('[cloudstick]\nremote_download_chunk_bytes=' + value + '\n')
                with self.assertRaises(ValueError):configured_chunk_bytes(config)

    def test_larger_chunk_launch_requires_bounded_explicit_negotiation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def runner(args, **kwargs):
                self.assertIn('--negotiate-chunks', args)
                self.assertEqual(args[args.index('--chunk-bytes') + 1], str(size))
                (root / 'producer.json').write_text('{"result":"idle"}')
            for size in (131072, 262144, 524288):
                transfer_once('https://api.example', 'https://relay.example', 'device', 'synthetic-key',
                              state=root, runtime=root, run=runner, max_chunk_bytes=size)
            for size in (True, 65537, 1048576):
                with self.assertRaises(ValueError):
                    transfer_once('https://api.example', 'https://relay.example', 'device', 'synthetic-key',
                                  state=root, runtime=root, run=runner, max_chunk_bytes=size)

    def test_qualification_reporting_filters_history_and_mailbox_keeps_off(self):
        import hashlib,time
        import retained_agent
        from appliance_runtime import apply_policy_mailbox
        from unittest.mock import Mock, MagicMock
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);snapshot=root/'state.json';policy=UploadPolicy(root/'policy.json')
            value={'observedAt':int(time.time()*1000),'state':{
                'files':[{'id':'qualification/a.pdf'},{'id':'unrelated/private.pdf'}],
                'events':[{'message':'unrelated event'}],'writing':[],
                'usbInventory':{'complete':True,'entries':[{'path':'qualification/a.pdf'},{'path':'unrelated/private.pdf'}]}}}
            snapshot.write_text(json.dumps(value))
            response=Mock();response.read.return_value=b'{"uploadPolicy":{"enabled":false,"revision":1}}'
            opener=MagicMock();opener.open.return_value.__enter__.return_value=response
            with patch.object(retained_agent.urllib.request,'build_opener',return_value=opener):
                retained_agent.forward_state('https://api.example/api/staging/downloads','synthetic-key',
                    'qualification',snapshot=snapshot,runtime=root)
            sent=json.loads(opener.open.call_args.args[0].data)
            self.assertEqual([f['id'] for f in sent['state']['files']],['qualification/a.pdf'])
            self.assertEqual(sent['state']['events'],[]);self.assertFalse(sent['state']['usbInventory']['complete'])
            digest=hashlib.sha256(b'synthetic-key').hexdigest()
            with self.assertRaises(ValueError):apply_policy_mailbox(policy,root/'desired-policy.json','https://wrong.example',digest)
            apply_policy_mailbox(policy,root/'desired-policy.json','https://api.example',digest)
            self.assertFalse(policy.allowed());self.assertIsNone(policy.snapshot()['applied_revision'])
            policy.acknowledge_idle();self.assertEqual(policy.snapshot()['applied_revision'],1)

    def test_stale_secondary_report_never_refreshes_backup_contact(self):
        import retained_agent
        from unittest.mock import Mock, MagicMock
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);snapshot=root/'state.json';snapshot.write_text('{"observedAt":0,"state":{}}')
            with patch.object(retained_agent.urllib.request,'build_opener') as opener:
                with self.assertRaisesRegex(ValueError,'stale'):
                    retained_agent.forward_state('https://api.example/api/staging/downloads','synthetic-key',snapshot=snapshot,runtime=root)
                opener.assert_not_called()


class AgentPollingRecoveryTests(unittest.TestCase):
    def test_disable_then_enable_refreshes_identity_and_failed_results_back_off(self):
        import retained_agent
        from unittest.mock import Mock
        profile=('https://backend.example/api/staging/downloads',None,'synthetic-key')
        def run(profiles,results):
            ticks=[]
            def sleep(delay):
                ticks.append(delay)
                if len(ticks)==len(profiles):raise KeyboardInterrupt()
            identities=Mock(return_value=('device','https://relay.example'))
            with patch.object(retained_agent,'configuration',side_effect=profiles),patch.object(retained_agent,'identity',identities),patch.object(retained_agent,'transfer_once',side_effect=results),patch.object(retained_agent,'connection_reuse',return_value=False),patch.object(retained_agent.time,'sleep',side_effect=sleep):
                with self.assertRaises(KeyboardInterrupt):retained_agent.worker()
            return identities.call_count,ticks
        self.assertEqual(run([profile,None,profile],[{'result':'idle'},{'result':'response-served'}])[0],2)
        count,ticks=run([profile,profile],[{'result':'failed','error':'never log this'},{'result':'idle'}])
        self.assertEqual(count,2);self.assertEqual(ticks,[20,10])
