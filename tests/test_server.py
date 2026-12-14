import fcntl
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jobs
import release
import routes


def site(path='', verify='/'):
    return {'config': {'Domain': 'example.org', 'Path': path, 'Verify': verify}, 'port': 12345}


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
        self.enterContext(patch.dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}'))
        docker = root / 'docker'
        docker.write_text('#!/bin/sh\necho "$@"\n[ "$3" != fail ]\n')
        docker.chmod(0o700)
        self.app = root / 'notes'
        self.app.mkdir()
        self.job = {'Name': 'backup', 'Interval': 600, 'Command': ['backup']}
        self.current = {'config': {'Jobs': [self.job]}, 'id': 'live', 'revision': 'abc'}
        self.publish()

    def publish(self):
        (self.app / 'state.json').write_text(json.dumps({'current': self.current}))

    def test_timer_rechecks_active_release_and_preserves_last_success(self):
        jobs.run('notes', 'backup', scheduled=True)
        first = jobs.history('notes', 'backup')
        self.assertEqual(first['status'], 'ok')
        self.current['id'] = 'replacement'
        self.job['Command'] = ['fail']
        self.publish()
        jobs.run('notes', 'backup', scheduled=True)
        self.assertEqual(first, jobs.history('notes', 'backup'))
        with self.assertRaises(RuntimeError):
            jobs.run('notes', 'backup')
        latest = jobs.history('notes', 'backup')
        self.assertEqual(first['success'], latest['success'])
        self.assertEqual(latest['status'], 'failed (1)')
        self.assertEqual((self.app / 'jobs/backup/output').read_text(), 'exec replacement fail\n')
        self.current['config']['Jobs'] = []
        self.publish()
        with self.assertRaises(ValueError):
            jobs.run('notes', 'backup')

    def test_timer_skips_a_deploy_or_an_active_run(self):
        folder = self.app / 'jobs/backup'
        folder.mkdir(parents=True)
        for path in [jobs.LOCK, folder / 'lock']:
            with path.open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                jobs.run('notes', 'backup', scheduled=True)
                self.assertFalse(jobs.history('notes', 'backup'))
                with self.assertRaises(RuntimeError):
                    jobs.run('notes', 'backup')
