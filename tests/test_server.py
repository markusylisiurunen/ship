import fcntl
import json
import io
import subprocess
import tempfile
import unittest
from contextlib import chdir, contextmanager
from pathlib import Path
from unittest.mock import patch

import baseline
import jobs
import main
import release
import routes


def site(path='', verify='/'):
    return {'config': {'Domain': 'example.org', 'Path': path, 'Verify': verify}, 'port': 12345}


class Setup(unittest.TestCase):
    def test_setup_preserves_routes_and_matches_later_deploys(self):
        apps = {'web': site(verify='/live'), 'api': site('/api')}
        expected = routes.render(apps)
        old = '{\n\tadmin localhost:2019\n}\n' + expected[len(baseline.CADDY_GLOBALS):]
        self.assertEqual(baseline.migrate_caddy(old), expected)
        self.assertEqual(baseline.migrate_caddy(expected), expected)
        with self.assertRaises(ValueError):
            baseline.migrate_caddy('custom site')

    def test_setup_preserves_unrelated_docker_settings(self):
        config = {'data-root': '/mnt/docker', 'default-network-opts': {'bridge': {'mtu': '1400'}}}
        text = baseline.docker_config(config)
        result = json.loads(text)
        self.assertEqual(result['data-root'], '/mnt/docker')
        self.assertEqual(result['default-network-opts']['bridge']['mtu'], '1400')
        self.assertEqual(baseline.docker_config(result), text)


class Routing(unittest.TestCase):
    def test_conflicts_match_caddy_path_semantics(self):
        for web, api in [(site(), site()), (site('/api'), site('/API')),
                         (site(verify='/API/ready'), site('/api'))]:
            with self.subTest(web=web, api=api), self.assertRaises(ValueError):
                routes.render({'web': web, 'api': api})

    def test_public_command_check_still_verifies_https(self):
        app = site('/api', '/live')
        app['id'] = 'candidate'
        app['config']['Check'] = {'Command': ['/ready']}
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '204')) as run:
            routes.wait_ready(app)
            self.assertEqual(run.call_args.args[0], ['docker', 'exec', 'candidate', '/ready'])
            routes.wait_ready(app, public=True)
            self.assertEqual(run.call_args.args[0][-1], 'https://example.org/api/live')

    def test_stopped_api_keeps_its_prefix(self):
        apps = {'web': {'current': site(verify='/apiary')},
                'api': {'current': site('/api'), 'stopped': True}}
        config = routes.render(release.active(apps))
        self.assertIn('path /api /api/*', config)
        self.assertLess(config.index('respond 503'), config.index('reverse_proxy'))


class Recovery(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(release, 'ROOT', root))

    def test_deploy_promotes_only_committed_secrets_and_recovers_after_interruption(self):
        self.enterContext(chdir(release.ROOT))
        folder = release.ROOT / 'notes'
        key = folder / 'secrets' / 'TOKEN'
        key.parent.mkdir(parents=True)
        key.write_text('original')
        config = {'App': 'notes', 'Server': 'box', 'Domain': '', 'Path': '', 'Deploy': 'overlap',
                  'Secrets': ['TOKEN'], 'Env': {'REGION': 'west'}, 'Network': '', 'StopSeconds': 10,
                  'Check': {'HTTP': ''}, 'Memory': '', 'CPUs': 0, 'Data': '', 'DockerSocket': True,
                  'Labels': {'dev.example.logs': 'notes'}}
        req = {'Action': 'deploy', 'App': 'notes', 'Revision': 'abc', 'Config': config,
               'SecretValues': {'TOKEN': 'new=secret'}}
        self.enterContext(patch.object(release, 'build'))

        def docker(*args):
            self.assertNotIn('new=secret', ' '.join(args))
            if args[0] == 'create':
                self.assertEqual(Path('env').read_text(), 'REGION=west\nTOKEN=new=secret\n')
                self.assertEqual(args[args.index('--pids-limit') + 1], '1024')
                self.assertIn('dev.example.logs=notes', args)
                self.assertIn('type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock', args)
                return 'candidate'
            return ''

        self.enterContext(patch.object(release, 'docker', docker))
        self.enterContext(patch.object(subprocess, 'run'))
        self.enterContext(patch.object(routes, 'apply'))
        with patch.object(routes, 'wait_ready', side_effect=RuntimeError('unready')):
            with self.assertRaises(RuntimeError):
                release.deploy(req, {})
        self.assertEqual(key.read_text(), 'original')
        self.assertNotIn('new=secret', (folder / 'failed.log').read_text())
        self.assertFalse((folder / 'pending-secrets').exists())

        with patch.object(routes, 'wait_ready'), patch.object(release, 'finish', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                release.deploy(req, release.states())
        self.assertNotIn('new=secret', (folder / 'state.json').read_text())
        state = release.states()['notes']
        release.finish('notes', state)
        self.assertEqual(key.read_text(), 'new=secret')
        self.assertFalse((folder / 'pending-secrets').exists())
        release.prepare({'Action': 'rollback', 'App': 'notes'}, {'previous': state['current']})
        self.assertIn('TOKEN=new=secret', Path('env').read_text())

    def test_failed_start_respects_exclusivity_and_restart_policy(self):
        for strategy, data, rollback, stopped, restarted in [
            ('exclusive', '', 'manual', True, False),
            ('exclusive', '/data', 'auto', False, True),
            ('overlap', '/data', 'manual', False, False),
        ]:
            config = {'Deploy': strategy, 'Rollback': rollback, 'Data': data}
            old = {'id': 'old', 'config': config}
            new = {'id': 'new', 'config': config, 'revision': 'abc'}
            state = {'current': old, 'pending': new}
            with (self.subTest(strategy=strategy, rollback=rollback),
                  patch.object(release, 'create'), patch.object(release, 'save'),
                  patch.object(release, 'docker', return_value='/notes') as docker,
                  patch.object(routes, 'apply'),
                  patch.object(routes, 'wait_ready', side_effect=[RuntimeError('unready'), None])):
                with self.assertRaises(RuntimeError):
                    release.activate('notes', state, {})
                # Recover from the persisted transition, including after an SSH interruption.
                state = json.loads(json.dumps(state))
                release.undo('notes', state, {'notes': state})
                calls = [call.args for call in docker.call_args_list]
                self.assertEqual(('stop', 'old') in calls, strategy == 'exclusive')
                self.assertEqual(('start', 'old') in calls, restarted)
                self.assertEqual(bool(state.get('stopped')), stopped)

    def test_failed_commit_keeps_automatic_restart_intent(self):
        config = {'Deploy': 'exclusive', 'Rollback': 'auto', 'Domain': ''}
        old = {'id': 'old', 'name': 'prior', 'config': config}
        new = {'id': 'new', 'config': config, 'revision': 'abc'}
        state = {'current': old, 'pending': new}

        def save(app, data):
            if 'retiring' in data:
                self.assertNotIn('restart', data['current'])
                raise OSError('commit failed')

        with (patch.object(release, 'create'), patch.object(release, 'save', side_effect=save),
              patch.object(release, 'docker', return_value='/notes') as docker,
              patch.object(routes, 'apply'), patch.object(routes, 'wait_ready')):
            with self.assertRaises(OSError):
                release.activate('notes', state, {})
            release.undo('notes', state, {'notes': state})
            docker.assert_any_call('start', 'old')
            self.assertNotIn('stopped', state)

    def test_failed_fallback_leaves_a_recoverable_stopped_release(self):
        state = {'current': {'id': 'old'}, 'stopped': True,
                 'pending': {'id': 'new', 'restart': True, 'revision': 'abc'}}
        with (patch.object(release, 'docker', return_value='') as docker,
              patch.object(release, 'save'), patch.object(routes, 'apply'),
              patch.object(routes, 'wait_ready', side_effect=RuntimeError('unready'))):
            release.undo('notes', state, {'notes': state})
            docker.assert_any_call('stop', 'old')
            self.assertTrue(state['stopped'])
            self.assertNotIn('pending', state)

    def test_failed_removal_blocks_another_writer(self):
        state = {'stopped': True, 'pending': {'id': 'writer', 'revision': 'abc'}}
        failure = subprocess.CalledProcessError(1, ['docker', 'rm'])
        with patch.object(release, 'docker', side_effect=['writer', 'writer', failure]):
            with self.assertRaises(subprocess.CalledProcessError):
                release.undo('notes', state, {'notes': state})
        self.assertIn('pending', state)


class Jobs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.enterContext(patch.multiple(jobs, ROOT=root, LOCK=root / 'lock', REBOOT=root / 'reboot'))
        self.enterContext(patch.object(jobs, 'engine', self.engine))
        self.exit_code = 0
        self.boot = 'initial'
        self.app = root / 'notes'
        self.app.mkdir()
        self.job = {'Name': 'backup', 'Interval': 600, 'Command': ['backup']}
        self.current = {'config': {'Jobs': [self.job]}, 'id': 'live', 'revision': 'abc'}
        self.publish()

    @contextmanager
    def engine(self, path, body=None):
        if path.endswith('/exec'):
            self.command = body['Cmd']
            data = {'Id': 'instance'}
        elif path == 'exec/instance/start':
            record = jobs.load(self.app / 'jobs/backup')
            self.assertEqual(record['exec'], 'instance')
            self.assertEqual(record['status'], 'running')
            self.exit_code = int(self.command == ['fail'])
            output = f'{record["container"]} {self.command[0]}'.encode()
            yield io.BytesIO(b'\x01\0\0\0' + len(output).to_bytes(4) + output)
            return
        elif path == 'exec/instance/json':
            data = {'Running': self.exit_code is None, 'ExitCode': self.exit_code}
        else:
            self.assertTrue(path.startswith('containers/'))
            data = {'State': {'Running': True, 'StartedAt': self.boot}}
        response = io.BytesIO(json.dumps(data).encode())
        response.status = 200
        yield response

    def publish(self):
        (self.app / 'state.json').write_text(json.dumps({'current': self.current}))

    def test_timer_rechecks_active_release_and_preserves_last_success(self):
        jobs.run('notes', 'backup', minute=600)
        first = jobs.history('notes', 'backup')
        self.assertEqual(first['status'], 'ok')
        self.current['id'] = 'replacement'
        self.job['Command'] = ['fail']
        self.publish()
        jobs.run('notes', 'backup', minute=600)
        self.assertEqual(first, jobs.history('notes', 'backup'))
        with self.assertRaises(RuntimeError):
            jobs.run('notes', 'backup')
        latest = jobs.history('notes', 'backup')
        self.assertEqual(first['success'], latest['success'])
        self.assertEqual(latest['status'], 'failed (1)')
        self.assertEqual((self.app / 'jobs/backup/output').read_text(), 'replacement fail')
        self.current['config']['Jobs'] = []
        self.publish()
        with self.assertRaises(ValueError):
            jobs.run('notes', 'backup')

    def test_interrupted_worker_blocks_retries_and_server_changes_until_exit(self):
        with patch.object(jobs, 'capture', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                jobs.run('notes', 'backup')
        self.exit_code = None
        for action in (lambda: jobs.run('notes', 'backup'), jobs.recover_all):
            with self.assertRaisesRegex(RuntimeError, 'instance'):
                action()
        self.exit_code = 0
        jobs.recover_all()
        self.assertEqual(jobs.history('notes', 'backup')['status'], 'ok')

    def test_unknown_exec_requires_proof_the_container_stopped(self):
        with patch.object(jobs, 'capture', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                jobs.run('notes', 'backup')
        original = jobs.inspect
        with patch.object(jobs, 'inspect', lambda path: None if path.startswith('exec/') else original(path)):
            with self.assertRaises(RuntimeError):
                jobs.recover_all()
            self.boot = 'restarted'
            jobs.recover_all()
            self.assertEqual(jobs.history('notes', 'backup')['status'], 'interrupted')

    def test_scheduling_uses_tick_minute_but_manual_runs_use_actual_start(self):
        self.job['Interval'] = 60
        self.publish()
        with patch.object(jobs.time, 'time', return_value=601):
            jobs.run('notes', 'backup', minute=600)
        self.assertEqual(jobs.history('notes', 'backup')['started'], 601)
        with patch.object(jobs.time, 'time', return_value=660.8), patch.object(subprocess, 'run') as launch:
            jobs.tick()
            self.assertEqual(launch.call_args.args[0][-1], '660')
            jobs.run('notes', 'backup', minute=660)
        self.assertEqual(jobs.history('notes', 'backup')['started'], 660)
        with patch.object(jobs.time, 'time', return_value=675):
            jobs.run('notes', 'backup')
        jobs.run('notes', 'backup', minute=720)
        self.assertEqual(jobs.history('notes', 'backup')['started'], 675)

    def test_server_change_waits_for_backup_and_keeps_exclusive_access(self):
        with jobs.LOCK.open('a') as backup, jobs.LOCK.open('a') as change:
            fcntl.flock(backup, fcntl.LOCK_SH)
            with patch.object(main.time, 'sleep', side_effect=lambda _: backup.close()):
                main.acquire_lock(change, 'deploy')
            self.assertTrue(main.busy())

    def test_maintenance_times_out_while_backup_holds_lock(self):
        with jobs.LOCK.open('a') as backup, jobs.LOCK.open('a') as change:
            fcntl.flock(backup, fcntl.LOCK_SH)
            with patch.object(main, 'time') as clock:
                clock.monotonic.side_effect = [0, 60]
                with self.assertRaisesRegex(RuntimeError, 'did not start'):
                    main.acquire_lock(change, 'maintain')

    def test_timer_skips_a_deploy_or_an_active_run(self):
        folder = self.app / 'jobs/backup'
        folder.mkdir(parents=True)
        for path in [jobs.LOCK, folder / 'lock']:
            with path.open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                jobs.run('notes', 'backup', minute=600)
                self.assertFalse(jobs.history('notes', 'backup'))
                with self.assertRaises(RuntimeError):
                    jobs.run('notes', 'backup')
