import os
import subprocess
import time
from pathlib import Path

from baseline import CADDY_GLOBALS


CADDYFILE = Path('/etc/caddy/Caddyfile')


def sites_for(releases):
    sites = {}
    for name, release in releases.items():
        config = release['config']
        domain, path = config['Domain'], config['Path'].lower()
        if not domain:
            continue
        routes = sites.setdefault(domain, {})
        if path in routes:
            raise ValueError(f'{domain}{path} claimed by both {routes[path][0]} and {name}')
        routes[path] = (name, release['port'])

    for domain, routes in sites.items():
        for path, (name, _) in routes.items():
            check = path + releases[name]['config']['Verify'].lower()
            for other in routes:
                if len(other) > len(path) and (check == other or check.startswith(other + '/')):
                    raise ValueError(f'{domain}{check} HTTPS check for {name} would reach {routes[other][0]}')
    return sites


def render(releases):
    lines = [CADDY_GLOBALS.rstrip()]
    for domain, routes in sorted(sites_for(releases).items()):
        lines += ['', f'{domain} {{', '\troute {']
        # Match complete path segments, longest first, with the root last.
        for path in sorted(routes, key=len, reverse=True):
            name, port = routes[path]
            if path:
                lines += [f'\t\t@{name} path {path} {path}/*',
                          f'\t\thandle @{name} {{', f'\t\t\turi strip_prefix {path}']
            else:
                lines.append('\t\thandle {')
            handler = f'reverse_proxy 127.0.0.1:{port}' if port else 'respond 503'
            lines += [f'\t\t\t{handler}', '\t\t}']
        if '' not in routes:
            lines.append('\t\trespond 404')
        lines += ['\t}', '}']
    return '\n'.join(lines) + '\n'


def apply(releases, force=False):
    text = render(releases)
    if not force and CADDYFILE.read_text() == text:
        return
    candidate = CADDYFILE.with_suffix('.next')
    candidate.write_text(text)
    candidate.chmod(0o644)
    result = subprocess.run(['caddy', 'reload', '--adapter', 'caddyfile', '--config', candidate],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    os.replace(candidate, CADDYFILE)


def probe(release, public=False):
    config = release['config']
    if not public and config['Check']['Command']:
        try:
            result = subprocess.run(['docker', 'exec', release['id'], *config['Check']['Command']],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        except subprocess.TimeoutExpired:
            return 'command timed out'
        return 'ready' if result.returncode == 0 else f'command exited {result.returncode}'
    domain = config['Domain']
    args = ['curl', '--noproxy', '*', '-s', '--max-time', '3', '-o', '/dev/null', '-w', '%{http_code}']
    if public:
        args += ['--resolve', f'{domain}:443:127.0.0.1']
        url = f'https://{domain}{config["Path"]}'
    else:
        args += ['-H', 'Host: ' + (domain or config['App'])]
        url = f'http://127.0.0.1:{release["port"]}'
    path = config['Verify'] if public else config['Check']['HTTP']
    result = subprocess.run([*args, url + path], capture_output=True, text=True)
    if result.returncode:
        return 'unreachable'
    return 'ready' if result.stdout.startswith('2') else f'HTTP {result.stdout}'


def check(release, public, deadline):
    while True:
        status = probe(release, public)
        if status == 'ready' or time.monotonic() >= deadline:
            return status
        time.sleep(1)


def wait_ready(release, public=False):
    timeout = 90 if public else 30
    status = check(release, public, time.monotonic() + timeout)
    if status == 'ready':
        return
    if public:
        raise RuntimeError(f'HTTPS check failed ({status}). Check DNS, ports 80/443 and journalctl -u caddy')
    raise RuntimeError(f'readiness check failed after {timeout}s ({status})')
