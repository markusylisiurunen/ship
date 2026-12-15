import json
import secrets
import socket
import subprocess
import time
from pathlib import Path

import routes


ROOT = Path('/var/lib/ship/apps')


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def atomic_write(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_bytes(data)
    tmp.replace(path)


def save(app, state):
    atomic_write(ROOT / app / 'state.json', json.dumps(state, indent=2).encode())


def states():
    return {f.parent.name: json.loads(f.read_text()) for f in ROOT.glob('*/state.json')}


def active(apps):
    # Reserve stopped apps' paths. Never forward their requests to a parent site.
    return {name: (state['current'] | {'port': None} if state.get('stopped') else state['current'])
            for name, state in apps.items() if state.get('current')}


def environment(app, config, supplied):
    lines = [f'{key}={value}\n'.encode() for key, value in (config.get('Env') or {}).items()]
    for key in config['Secrets']:
        if supplied is not None:
            value = supplied[key].encode()
        else:
            path = ROOT / app / 'secrets' / key
            if not path.exists():
                raise ValueError(f'missing secret. Run ship secret set {key}')
            value = path.read_bytes()
        lines.append(key.encode() + b'=' + value + b'\n')
    Path('env').write_bytes(b''.join(lines))


def network(config):
    name = 'ship-' + config['Network'] if config['Network'] else 'ship.private.' + config['App']
    if name not in docker('network', 'ls', '--format', '{{.Name}}').splitlines():
        docker('network', 'create', name)
    return name


def build(release):
    started = time.monotonic()
    print('Building on the server…')
    # BuildKit hands the slice:prefix: parent to runc for each Dockerfile RUN.
    args = ['docker', 'build', '--cgroup-parent', 'shipbuild.slice:docker:', '--pull',
            '--build-arg', 'VERSION=' + release['revision'],
            '--tag', release['image'], '--label', 'ship.app=' + release['config']['App'], '-']
    with open('input', 'rb') as source, open('build.log', 'wb') as log:
        result = subprocess.run(args, stdin=source, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError('image build failed')
    Path('build.log').unlink()
    print(f'Built in {time.monotonic() - started:.1f}s')


def create(release):
    config = release['config']
    net = network(config)
    args = ['create', '--pull=never', '--init', '--name', release['name'], '--network', net,
            '--add-host', 'host.docker.internal:host-gateway', '--env-file', 'env',
            '--pids-limit', str(config.get('PIDs', 1024)),
            '--security-opt', 'no-new-privileges', '--log-driver', 'local',
            '--log-opt', 'max-size=10m', '--log-opt', 'max-file=3',
            '--stop-timeout', str(config['StopSeconds'])]
    if config['Domain'] or config['Check']['HTTP']:
        # Caddy needs a stable loopback address across Docker restarts.
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            release['port'] = sock.getsockname()[1]
        args += ['-p', f'127.0.0.1:{release["port"]}:{config["Port"]}']
    if config['Memory']:
        args += ['--memory', config['Memory']]
    if config['CPUs']:
        args += ['--cpus', str(config['CPUs'])]
    for key, value in (config.get('Labels') or {}).items():
        args += ['--label', f'{key}={value}']
    if config.get('DockerSocket'):
        args += ['--mount', 'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock']
    if config['Data']:
        args += ['--mount', f'type=volume,source=ship-{config["App"]},target={config["Data"]}']
    release['id'] = docker(*args, release['image'])
    Path('env').unlink()


def remove(candidate):
    # Never clear a pending operation while its container could still own data.
    if 'id' in candidate:
        ident = candidate['id']
        exists = ident in docker('ps', '-aq', '--no-trunc').splitlines()
    else:
        ident = candidate['name']
        exists = ident in docker('ps', '-a', '--format', '{{.Names}}').splitlines()
    if exists:
        docker('stop', ident)
        docker('rm', ident)


def undo(app, state, apps):
    pending = state['pending']
    remove(pending)
    old = state.get('current')
    if pending.get('stopping') or pending.get('restart'):
        # Only the transition that stopped a running release may restart it.
        try:
            docker('start', old['id'])
            routes.wait_ready(old)
        except (RuntimeError, subprocess.CalledProcessError) as error:
            # A broken fallback must not pin the entire server in recovery.
            print(f'Could not restore the old release: {error}')
            docker('stop', old['id'])
            state['stopped'] = True
        else:
            state.pop('stopped', None)
    if old and not state.get('stopped'):
        if docker('inspect', '-f', '{{.Name}}', old['id']) != '/' + app:
            docker('rename', old['id'], app)
    if 'id' in pending:
        routes.apply(active(apps), force=True)
    (ROOT / app / 'pending-secrets').unlink(missing_ok=True)
    state.pop('pending')
    state['failed'] = pending['revision']
    save(app, state)


def finish(app, state):
    # The state commit decides whether to keep the new secrets. Replay all
    # writes under the lock if the worker stopped partway through.
    folder = ROOT / app
    staged = folder / 'pending-secrets'
    if staged.exists():
        (folder / 'secrets').mkdir(exist_ok=True)
        values = json.loads(staged.read_bytes())
        for key in state['current']['config']['Secrets']:
            atomic_write(folder / 'secrets' / key, values[key].encode())
        staged.unlink()
    if state.get('retiring'):
        remove(state['previous'])
        del state['retiring']
        save(app, state)


def prepare(req, state):
    if req['Action'] == 'rollback':
        # After an exclusive start fails, current is still the last good release.
        target = state.get('current' if state.get('stopped') else 'previous')
        if not target:
            raise ValueError('no earlier release to restore')
        config, revision, image = target['config'], target['revision'], target['image']
    else:
        config, revision = req['Config'], req['Revision']
        image = f'ship/{req["App"]}:{secrets.token_hex(8)}'
    print(f'{config["App"]} → {config["Server"]}  {revision[:8]}')
    environment(req['App'], config, req.get('SecretValues'))
    return dict(config=config, revision=revision, image=image, port=None, name='ship.' + secrets.token_hex(10))


def activate(app, state, following):
    old, candidate = state.get('current'), state['pending']
    config = candidate['config']
    create(candidate)
    exclusive = config['Deploy'] == 'exclusive' or (old and old['config']['Deploy'] == 'exclusive')
    if old and exclusive and not state.get('stopped'):
        print('Stopping the old release for exclusive deployment…')
        candidate['stopping'] = True
        save(app, state)
        docker('stop', old['id'])
        del candidate['stopping']
        state['stopped'] = True
        candidate['restart'] = config['Rollback'] == 'auto'
    save(app, state)
    docker('start', candidate['id'])
    print('Checking readiness…')
    routes.wait_ready(candidate)

    # The Docker name is also the private DNS entry. Only give it to a ready app.
    if old and docker('inspect', '-f', '{{.Name}}', old['id']) == '/' + app:
        docker('rename', old['id'], old['name'])
    docker('rename', candidate['id'], app)
    routes.apply(following)
    if config['Domain']:
        print('Verifying HTTPS…')
        routes.wait_ready(candidate, public=True)
    docker('update', '--restart', 'unless-stopped', candidate['id'])
    current = candidate.copy()
    current.pop('restart', None)
    committed = {'current': current, 'previous': old, 'retiring': bool(old)}
    save(app, committed)
    return committed


def record_failure(folder, candidate, error):
    with (folder / 'failed.log').open('wb', buffering=0) as log:
        log.write((str(error) + '\n').encode())
        if Path('build.log').exists():
            subprocess.run(['tail', '-n', '100', 'build.log'], stdout=log)
        if 'id' in candidate:
            subprocess.run(['docker', 'logs', '--tail', '100', candidate['id']],
                           stdout=log, stderr=subprocess.STDOUT)


def deploy(req, apps):
    app = req['App']
    folder = ROOT / app
    folder.mkdir(parents=True, exist_ok=True)
    state = apps.setdefault(app, {})
    candidate = prepare(req, state)
    following = active(apps) | {app: candidate}
    routes.sites_for(following)
    state['pending'] = candidate
    save(app, state)
    try:
        if req['Action'] == 'deploy':
            build(candidate)
            if req.get('SecretValues'):
                (folder / 'pending-secrets').write_bytes(json.dumps(req['SecretValues']).encode())
        committed = activate(app, state, following)
    except Exception as error:
        print(error)
        try:
            record_failure(folder, candidate, error)
        finally:
            undo(app, state, apps)
        if state.get('stopped'):
            print('App stopped. Check data compatibility before running ship rollback.')
        elif state.get('current'):
            print(f'Kept {state["current"]["revision"][:8]} active.')
        raise RuntimeError('deployment failed. See ship logs --failed') from error
    finish(app, committed)
    config = candidate['config']
    location = ('https://' + config['Domain'] + config['Path'] if config['Domain']
                else f'{app} (private)')
    print(f'Live at {location}')
