"""One systemd timer reads the committed releases. No per-release schedules to reconcile."""

import fcntl
import http.client
import json
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path


ROOT = Path('/var/lib/ship/apps')
SCRIPT = ROOT.parent / 'jobs.py'
LOCK = Path('/run/ship.lock')
REBOOT = Path('/run/ship-reboot')


def install():
    units = Path('/etc/systemd/system')
    files = {
        SCRIPT: Path(__file__).read_bytes(),
        units / 'ship-jobs.service': b'''[Unit]
After=docker.service
[Service]
Type=oneshot
UMask=0077
ExecStart=/usr/bin/python3 -I /var/lib/ship/jobs.py
''',
        units / 'ship-jobs.timer': b'''[Timer]
OnCalendar=minutely
AccuracySec=1s
[Install]
WantedBy=timers.target
''',
    }
    for path, data in files.items():
        if not path.exists() or path.read_bytes() != data:
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(data)
            tmp.replace(path)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', '--now', 'ship-jobs.timer'], check=True)


def load(folder):
    path = folder / 'result.json'
    return json.loads(path.read_text()) if path.exists() else {}


def history(app, name):
    folder = ROOT / app / 'jobs' / name
    record = load(folder)
    if record.get('status') == 'running':
        with (folder / 'lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return record
            record['status'] = 'worker interrupted, awaiting Docker confirmation'
    return record


def due(record, job, minute):
    return not record or minute >= record['baseline'] + job['Interval']


def active(state):
    return state.get('current') and not (state.get('pending') or state.get('stopped') or state.get('retiring'))


def tick():
    minute = int(time.time()) // 60 * 60
    for path in ROOT.glob('*/state.json'):
        state = json.loads(path.read_text())
        if not active(state):
            continue
        app = path.parent.name
        for job in state['current']['config']['Jobs']:
            name = job['Name']
            record = load(path.parent / 'jobs' / name)
            # Reconcile a lost worker before Docker collects the exec record,
            # even if the next run is hours away. A live worker holds the lock.
            if record.get('status') == 'running' or due(record, job, minute):
                # Independent units let a long backup run across other jobs' ticks.
                subprocess.run(['systemd-run', '--quiet', '--collect', '-p', 'UMask=0077',
                                '/usr/bin/python3', '-I', str(SCRIPT), app, name, str(minute)], check=True)


def run(app, name, minute=None):
    with LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            if minute is not None:
                return
            raise RuntimeError('another Ship operation is running') from None
        state = json.loads((ROOT / app / 'state.json').read_text())
        if REBOOT.exists() or not active(state):
            raise RuntimeError(f'{app} has no active release available for jobs')
        current = state['current']
        job = next((j for j in current['config']['Jobs'] if j['Name'] == name), None)
        if not job:
            raise ValueError(f'no job named {name} in the active release')
        folder = ROOT / app / 'jobs' / name
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / 'lock').open('a') as job_lock:
            try:
                fcntl.flock(job_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if minute is not None:
                    return
                raise RuntimeError(f'{name} is already running') from None
            record = load(folder)
            if record.get('status') == 'running':
                finish(folder, record)
            if minute is not None and not due(record, job, minute):
                return
            execute(folder, current, job, record, minute)


@contextmanager
def engine(path, body=None):
    # Docker 28 supports API 1.48. Without an Upgrade header, exec start
    # returns a regular HTTP 200 followed by multiplexed stdout/stderr.
    conn = http.client.HTTPConnection('localhost')
    try:
        conn.sock = socket.socket(socket.AF_UNIX)
        if not path.endswith('/start'):
            conn.sock.settimeout(10)
        conn.sock.connect('/var/run/docker.sock')
        if body is None:
            conn.request('GET', '/v1.48/' + path)
        else:
            conn.request('POST', '/v1.48/' + path, json.dumps(body), {'Content-Type': 'application/json'})
        with conn.getresponse() as response:
            if response.status not in (200, 201) and not (body is None and response.status == 404):
                raise RuntimeError(f'Docker {path} returned HTTP {response.status}')
            yield response
    except http.client.HTTPException as error:
        raise RuntimeError(f'Docker {path} connection interrupted') from error
    finally:
        conn.close()


def inspect(path):
    with engine(path + '/json') as response:
        return None if response.status == 404 else json.load(response)


def save(folder, record):
    tmp = folder / 'result.tmp'
    tmp.write_text(json.dumps(record))
    tmp.replace(folder / 'result.json')


def recover_all():
    # Called under the exclusive server lock. No worker still owns these runs.
    for path in ROOT.glob('*/jobs/*/result.json'):
        record = json.loads(path.read_text())
        if record['status'] == 'running':
            finish(path.parent, record)


def finish(folder, record):
    ident = record['exec']
    container = record['container']
    message = (f'{folder.parents[1].name}:{folder.name} may still be running (Docker exec {ident}). '
               f'Check docker top {container} before retrying')
    try:
        info = inspect(f'exec/{ident}')
        if info and not info['Running'] and info['ExitCode'] is not None:
            code = info['ExitCode']
            if code == 0:
                record.update(status='ok', success=int(time.time()))
            else:
                record['status'] = f'failed ({code})'
        else:
            # Docker can forget an exec. Only a stopped or replaced container
            # process proves the old command cannot still be writing.
            app = inspect(f'containers/{container}')
            if app and app['State']['Running'] and app['State']['StartedAt'] == record['boot']:
                raise RuntimeError('no confirmed exit')
            record['status'] = 'interrupted'
    except (OSError, ValueError, RuntimeError) as error:
        raise RuntimeError(message) from error
    save(folder, record)


def capture(stream):
    output = bytearray()
    while header := stream.read(8):
        if len(header) != 8:
            raise RuntimeError('truncated Docker output header')
        remaining = int.from_bytes(header[4:])
        while remaining:
            chunk = stream.read(min(remaining, 65536))
            if not chunk:
                raise RuntimeError('truncated Docker output')
            output.extend(chunk)
            del output[:-65536]
            remaining -= len(chunk)
    return output


def execute(folder, current, job, record, minute):
    container = current['id']
    options = {'Cmd': job['Command'], 'AttachStdout': True, 'AttachStderr': True}
    with engine(f'containers/{container}/exec', options) as response:
        ident = json.load(response)['Id']
    app = inspect(f'containers/{container}')
    if not app or not app['State']['Running']:
        raise RuntimeError('job container is no longer running')
    boot = app['State']['StartedAt']
    started = int(time.time())
    record.update(started=started, baseline=started if minute is None else minute, status='running',
                  revision=current['revision'], container=container, boot=boot, exec=ident)
    save(folder, record)
    with (folder / 'output').open('wb') as log, engine(f'exec/{ident}/start', {}) as stream:
        log.write(capture(stream))
    finish(folder, record)
    if record['status'] != 'ok':
        raise RuntimeError(f'{job["Name"]} failed. See ship logs --job {job["Name"]}')


if __name__ == '__main__':
    try:
        if len(sys.argv) == 1:
            tick()
        elif sys.argv[1] == '--recover':
            recover_all()
        else:
            run(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f'ship: {error}')
