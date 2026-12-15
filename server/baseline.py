"""Configuration shared by initial setup, upgrades and subsequent route changes."""

import json
import subprocess
from pathlib import Path


CADDY_GLOBALS = '''{
	admin unix//run/ship-caddy/admin.sock
	servers {
		timeouts {
			read_header 10s
			idle 2m
		}
	}
}
'''


def migrate_caddy(text):
    if text == '{\n\tadmin off\n}\n':
        return CADDY_GLOBALS
    if text.startswith(CADDY_GLOBALS):
        return text
    old = '{\n\tadmin localhost:2019\n}\n'
    if not text.startswith(old):
        raise ValueError('unexpected Caddyfile header; refusing to replace existing routes')
    return CADDY_GLOBALS + text[len(old):]


def docker_config(config):
    config.update({'live-restore': False, 'shutdown-timeout': 60, 'ip': '127.0.0.1',
                   'log-driver': 'local', 'log-opts': {'max-size': '10m', 'max-file': '3', 'compress': 'true'}})
    bridge = config.setdefault('default-network-opts', {}).setdefault('bridge', {})
    bridge['com.docker.network.bridge.host_binding_ipv4'] = '127.0.0.1'
    config.setdefault('builder', {})['gc'] = {'enabled': True, 'defaultMaxUsedSpace': '10GB'}
    return json.dumps(config, indent=2, sort_keys=True) + '\n'


def install(path, text, service, validate):
    if path.exists() and path.read_text() == text:
        return
    candidate = path.with_suffix('.ship-next')
    candidate.write_text(text)
    candidate.chmod(0o600 if service == 'docker' else 0o644)
    subprocess.run([*validate, candidate], check=True)
    # A disconnected setup must still restart the service on retry.
    Path(f'/var/lib/ship/restart-{service}').touch()
    candidate.replace(path)


if __name__ == '__main__':
    caddy = Path('/etc/caddy/Caddyfile')
    install(caddy, migrate_caddy(caddy.read_text()), 'caddy',
            ['caddy', 'validate', '--adapter', 'caddyfile', '--config'])
    docker = Path('/etc/docker/daemon.json')
    install(docker, docker_config(json.loads(docker.read_text()) if docker.exists() else {}),
            'docker', ['dockerd', '--validate', '--config-file'])
