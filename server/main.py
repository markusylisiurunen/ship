import fcntl
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import release
import routes
from release import ROOT, docker


REBOOT = Path('/run/reboot-required')
WORK = Path.cwd()


def busy():
    with open('/run/ship.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def status(apps, app, warming=False):
    deadline = time.monotonic() + (30 if warming else 0)
    free = shutil.disk_usage(ROOT.parent).free / 1e9
    print(f'{free:.1f} GB free' + (' · reboot required' if REBOOT.exists() else ''))
    if app and app not in apps:
        raise ValueError(f'{app} has not been deployed')
    if not apps:
        print('No apps deployed yet.')
    healthy = True
    for name in sorted([app] if app else apps):
        state = apps[name]
        current = state.get('current')
        details = []
        if not current:
            details.append('not deployed')
            healthy = False
        else:
            config = current['config']
            if state.get('stopped'):
                health = 'stopped'
            else:
                code = routes.check(current, bool(config['Domain']), deadline)
                health = 'healthy' if code.startswith('2') else f'unhealthy ({code})'
            healthy &= health == 'healthy'
            details.extend([current['revision'][:8], health])
            if config['Domain']:
                details.append(config['Domain'] + config['Path'])
            if config['Network']:
                details.append(f'{config["Network"]} → {name}:{config["Port"]}')
        if state.get('pending') or state.get('retiring'):
            if not busy():
                details.append('interrupted. Retry deploy to recover')
                healthy = False
            elif state.get('pending'):
                details.append('deploying ' + state['pending']['revision'][:8])
            else:
                details.append('retiring old release')
        elif state.get('failed'):
            details.append('last deploy failed: ' + state['failed'][:8])
        print(name, *details, sep='  ')
    return 0 if healthy else 1


def logs(req, state):
    if req['Failed']:
        path = ROOT / req['App'] / 'failed.log'
        if not path.exists():
            raise ValueError('no failed deployment recorded')
        print(path.read_text(errors='replace'), end='')
        return
    if not state.get('current'):
        raise ValueError('no release to inspect. Try ship logs --failed')
    args = ['docker', 'logs', '--tail', '100']
    if req['Follow']:
        args.append('-f')
    subprocess.run([*args, state['current']['id']], check=True)


def maintain(req, apps):
    print('Updating packages…')
    with open('maintenance.log', 'wb') as log:
        result = subprocess.run(['bash', 'server/maintain.sh'], stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        sys.stderr.buffer.write(Path('maintenance.log').read_bytes())
        raise RuntimeError('package upgrade failed')
    for name, state in apps.items():
        keep = {r['image'] for r in (state.get('current'), state.get('previous')) if r}
        tags = docker('image', 'ls', '--filter', f'label=ship.app={name}',
                      '--format', '{{.Repository}}:{{.Tag}}', f'ship/{name}')
        for tag in tags.splitlines():
            if tag not in keep and not tag.endswith(':<none>'):
                docker('image', 'rm', tag)
    if REBOOT.exists() and req['Reboot']:
        subprocess.run(['systemd-run', '--quiet', '--on-active=4s', '/usr/bin/systemctl', 'reboot'], check=True)
        Path('/run/ship-reboot').touch()
        return 42
    return status(apps, '', warming=True)


def mutate(req):
    with open('/run/ship.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('another Ship operation is running. Check ship status and retry') from None
        if Path('/run/ship-reboot').exists():
            raise RuntimeError('reboot scheduled. Retry after the server restarts')
        apps = release.states()
        for name, state in apps.items():
            if state.get('pending'):
                print(f'Recovering interrupted deployment of {name}…')
                release.undo(name, state, apps)
            if state.get('retiring'):
                release.retire(name, state)
        if req['Action'] == 'maintain':
            return maintain(req, apps)
        if req['Action'] == 'secret':
            folder = ROOT / req['App'] / 'secrets'
            folder.mkdir(parents=True, exist_ok=True)
            release.atomic_write(folder / req['Key'], Path('input').read_bytes())
            print(f'Saved for {req["App"]}. Takes effect on the next deploy.')
            return
        release.deploy(req, apps)


def run_job():
    # The unit owns the upload and log. Losing the SSH reader must not interrupt
    # a release or leave its credentials on disk.
    with open('output', 'w+b') as output:
        job = subprocess.Popen(['systemd-run', '--wait', '--collect', '--quiet',
                                '-p', f'WorkingDirectory={WORK}', '-p', 'UMask=0077',
                                '-p', f'StandardOutput=append:{WORK}/output', '-p', 'StandardError=inherit',
                                '-p', f'ExecStopPost=/usr/bin/rm -rf -- {WORK}',
                                '/usr/bin/python3', '-u', 'server/main.py', 'worker'])
        while job.poll() is None:
            shutil.copyfileobj(output, sys.stdout.buffer)
            time.sleep(0.15)
        shutil.copyfileobj(output, sys.stdout.buffer)
        if job.returncode not in (0, 1, 42):
            raise RuntimeError('server job interrupted. Check ship status before retrying')
        return job.returncode


def main():
    if not re.fullmatch(r'/var/tmp/ship\.[a-zA-Z0-9]{10}', str(WORK)):
        raise ValueError('run the ship CLI instead')
    req = json.loads(Path('request.json').read_text())
    action = req['Action']
    if not (ROOT.parent / 'ready').exists():
        shutil.rmtree(WORK)
        raise ValueError('run ship setup first')
    if action in ('deploy', 'rollback', 'maintain'):
        if len(sys.argv) == 1:
            return run_job()
        return mutate(req)
    try:
        if action == 'status':
            return status(release.states(), req['App'], warming=req['Reboot'])
        if action == 'logs':
            return logs(req, release.states().get(req['App'], {}))
        return mutate(req)
    finally:
        shutil.rmtree(WORK)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'ship: {error}')
