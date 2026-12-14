"""One systemd timer reads the committed releases. No per-release schedules to reconcile."""

import fcntl
import json
import subprocess
import sys
import time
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


def history(app, name):
    path = ROOT / app / 'jobs' / name / 'result.json'
    if not path.exists():
        return {}
    record = json.loads(path.read_text())
    if record['status'] == 'running':
        with (path.parent / 'lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return record
            record['status'] = 'interrupted'
    return record


def due(record, job):
    return time.time() >= record.get('started', 0) + job['Interval']


def active(state):
    return state.get('current') and not (state.get('pending') or state.get('stopped') or state.get('retiring'))


def tick():
    for path in ROOT.glob('*/state.json'):
        state = json.loads(path.read_text())
        if not active(state):
            continue
        app = path.parent.name
        for job in state['current']['config']['Jobs']:
            name = job['Name']
            if due(history(app, name), job):
                # Independent units let a long backup run across other jobs' ticks.
                subprocess.run(['systemd-run', '--quiet', '--collect', '-p', 'UMask=0077',
                                '/usr/bin/python3', '-I', str(SCRIPT), app, name], check=True)


def run(app, name, scheduled=False):
    with LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            if scheduled:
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
                if scheduled:
                    return
                raise RuntimeError(f'{name} is already running') from None
            record = history(app, name)
            if scheduled and not due(record, job):
                return
            execute(folder, current, job, record)


def execute(folder, current, job, record):
    def save():
        tmp = folder / 'result.tmp'
        tmp.write_text(json.dumps(record))
        tmp.replace(folder / 'result.json')

    record.update(started=int(time.time()), status='running', revision=current['revision'])
    save()
    # Keep only the end of the last run, even for a noisy command.
    with (folder / 'output').open('wb') as log, subprocess.Popen(
            ['docker', 'exec', current['id'], *job['Command']],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as result:
        subprocess.run(['tail', '-c', '65536'], stdin=result.stdout, stdout=log, check=True)
    if result.returncode == 0:
        record.update(status='ok', success=int(time.time()))
    else:
        record['status'] = f'failed ({result.returncode})'
    save()
    if result.returncode:
        raise RuntimeError(f'{job["Name"]} failed. See ship logs --job {job["Name"]}')


if __name__ == '__main__':
    if len(sys.argv) == 1:
        tick()
    else:
        run(*sys.argv[1:], scheduled=True)
