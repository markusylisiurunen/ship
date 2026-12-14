import subprocess
import unittest
from unittest.mock import patch

import release
import routes


def site(path='', health='/'):
    return {'config': {'Domain': 'example.org', 'Path': path, 'Health': health}, 'port': 12345}


class Routing(unittest.TestCase):
    def test_conflicts_match_caddy_path_semantics(self):
        for web, api in [(site(), site()), (site('/api'), site('/API')),
                         (site(health='/API/ready'), site('/api'))]:
            with self.subTest(web=web, api=api), self.assertRaises(ValueError):
                routes.render({'web': web, 'api': api})

    def test_stopped_api_keeps_its_prefix(self):
        apps = {'web': {'current': site(health='/apiary')},
                'api': {'current': site('/api'), 'stopped': True}}
        config = routes.render(release.active(apps))
        self.assertIn('path /api /api/*', config)
        self.assertLess(config.index('respond 503'), config.index('reverse_proxy'))


class Recovery(unittest.TestCase):
    def test_failed_removal_blocks_another_writer(self):
        state = {'stopped': True, 'pending': {'id': 'writer', 'revision': 'abc'}}
        failure = subprocess.CalledProcessError(1, ['docker', 'rm'])
        with patch.object(release, 'docker', side_effect=['writer', 'writer', failure]):
            with self.assertRaises(subprocess.CalledProcessError):
                release.undo('notes', state, {'notes': state})
        self.assertIn('pending', state)
