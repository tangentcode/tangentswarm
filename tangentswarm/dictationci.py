"""The weekly dictation check of platform (tangentswarm #839), as platform's dictation.yml runs it.

Run in a worktree of platform (scheduledci.dictation_groups starts it as one test-slot job):

  1. the release build of mna;
  2. the Piper voice, downloaded once into --models;
  3. an STT service from the worktree's own svc/stt, on a free port of 127.0.0.1. It is not the
     host's minavo-stt service: that one runs an installed copy with another model;
  4. tools/mna/drives/dictation_long_take.py, with its evidence under --home (MNA_HOME). The
     evidence stays there until the next run.

Exit 0: the drive passed. The STT service ends with this process on every path. Standard library
only: it runs with python -I, outside the package.
"""
import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

VOICE = 'en_US-ryan-medium.onnx'
VOICE_URL = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium/'
DRIVE = 'tools/mna/drives/dictation_long_take.py'
STT_WAIT_S = 600  # the first start downloads the model
DRIVE_LIMIT_S = 1800  # as in dictation.yml


def say(text):
    print(f'dictation: {text}', flush=True)


def fetch(url, path, urlopen=urllib.request.urlopen):
    """Download url to path once. A download that fails halfway leaves no file at path."""
    if path.exists() and path.stat().st_size:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f'{path.name}.{os.getpid()}.part')
    try:
        with urlopen(url, timeout=60) as r, open(part, 'wb') as f:
            shutil.copyfileobj(r, f)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def healthy(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'{url}/healthz', timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def wait_stt(proc, url, limit=STT_WAIT_S, ok=healthy, sleep=time.sleep, clock=time.monotonic):
    """None when the STT service answers, else why it does not."""
    end = clock() + limit
    while clock() < end:
        if proc.poll() is not None:
            return f'the STT service exited {proc.returncode}'
        if ok(url):
            return None
        sleep(2)
    return f'the STT service did not answer in {limit} s'


def end(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    for name in ('piper', 'stt-python', 'models', 'home'):
        ap.add_argument(f'--{name}', required=True, type=Path)
    a = ap.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda n, _f: sys.exit(128 + n))  # so that the finally below runs
    top = Path.cwd()
    say('cargo build --release')
    rc = subprocess.run(['cargo', 'build', '--release'], cwd=top / 'tools/mna').returncode
    if rc:
        say(f'the release build of mna exited {rc}')
        return 1
    target = Path(os.environ.get('CARGO_TARGET_DIR') or top / 'tools/mna/target')
    for name in (VOICE, f'{VOICE}.json'):
        fetch(VOICE_URL + name, a.models / name)
    shutil.rmtree(a.home, ignore_errors=True)  # the evidence of the run before
    a.home.mkdir(parents=True)
    url = f'http://127.0.0.1:{free_port()}'
    log = a.home / 'stt.log'
    env = {**os.environ, 'STT_HOST': '127.0.0.1', 'STT_PORT': url.rsplit(':', 1)[1], 'STT_MODEL': 'base.en',
           'STT_COMPUTE': 'int8', 'STT_ALIGN': '', 'HF_HOME': str(a.models / 'hf')}
    with open(log, 'w') as out:
        stt = subprocess.Popen([str(a.stt_python), 'svc/stt/stt_service.py', '--warm'], cwd=top, env=env,
                               stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    try:
        why = wait_stt(stt, url)
        if why is None:
            say(f'the STT service answers on {url}; {DRIVE}')
            env = {**os.environ, 'PIPER_BIN': str(a.piper), 'PIPER_MODEL': str(a.models / VOICE), 'STT_URL': url,
                   'MNA': str(target / 'release/mna'), 'MNA_HOME': str(a.home)}
            try:
                rc = subprocess.run(['python3', DRIVE], cwd=top, env=env, timeout=DRIVE_LIMIT_S).returncode
                why = f'the drive exited {rc}' if rc else None
            except subprocess.TimeoutExpired:
                why = f'the drive did not end in {DRIVE_LIMIT_S} s'
    finally:
        end(stt)
    if why is None:
        say('pass')
        return 0
    say(f'{why}. Evidence: {a.home}/runs. The end of {log}:')
    print(log.read_text(errors='replace')[-3000:], flush=True)
    return 1


if __name__ == '__main__':
    sys.exit(main())
