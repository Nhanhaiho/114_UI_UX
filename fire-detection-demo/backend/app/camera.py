"""One local camera session with a latest-frame buffer and bounded reconnects."""
import ipaddress
import json
import secrets
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

router = APIRouter(prefix='/api/camera', tags=['Local camera'])


class Connection(BaseModel):
    host: str = '192.168.1.10'
    port: int = Field(default=554, ge=1, le=65535)
    username: str = Field(default='admin', min_length=1, max_length=128)
    password: SecretStr
    channel: int = Field(default=2, ge=1, le=64)
    stream: int = Field(default=0, ge=0, le=1)


class Session:
    def __init__(self, config):
        self.token = secrets.token_urlsafe(32)
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.state = 'connecting'
        self.jpeg = None
        self.frame_id = 0
        self.received = 0.0
        self.last_client = time.monotonic()
        self.process = None
        self.thread = threading.Thread(target=self.run, args=(config,), daemon=True)
        self.thread.start()

    def run(self, config):
        attempts = 0
        try:
            while not self.stop.is_set():
                proc = subprocess.Popen(
                    [sys.executable, '-m', 'app.camera_worker'],
                    cwd=Path(__file__).resolve().parents[1],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.process = proc
                if self.stop.is_set():
                    proc.terminate()
                    break
                data = config.model_dump()
                data['password'] = config.password.get_secret_value()
                proc.stdin.write((json.dumps(data) + '\n').encode())
                proc.stdin.close()
                del data
                live_started = None
                while not self.stop.is_set():
                    header = proc.stdout.read(4)
                    if len(header) != 4:
                        break
                    size = struct.unpack('!I', header)[0]
                    if not 0 < size <= 20 * 1024 * 1024:
                        break
                    jpeg = proc.stdout.read(size)
                    if len(jpeg) != size:
                        break
                    now = time.monotonic()
                    if now - self.last_client > 60:
                        self.stop.set()
                        break
                    if live_started is None:
                        live_started = now
                    # A brief successful read must not allow an endless retry loop.
                    if now - live_started > 30:
                        attempts = 0
                    with self.lock:
                        self.jpeg, self.received = jpeg, now
                        self.frame_id += 1
                        self.state = 'live'
                self.end_process(proc)
                with self.lock:
                    self.jpeg = None
                    self.state = 'disconnected'
                # Never retry a rejected initial login automatically.
                if self.stop.is_set() or live_started is None or attempts >= 3:
                    break
                attempts += 1
                with self.lock:
                    self.state = 'reconnecting'
                if self.stop.wait(2 * attempts):
                    break
        except Exception:
            with self.lock:
                self.jpeg = None
                self.state = 'disconnected'
        finally:
            if self.process is not None:
                self.end_process(self.process)
            with self.lock:
                self.jpeg = None
                self.state = 'disconnected'

    @staticmethod
    def end_process(proc):
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        if proc.stdout:
            proc.stdout.close()

    def close(self):
        self.stop.set()
        proc = self.process
        if proc is not None and proc.poll() is None:
            proc.terminate()
        self.thread.join(timeout=5)

    def snapshot(self):
        with self.lock:
            age = time.monotonic() - self.received if self.received else None
            fresh = self.jpeg is not None and age is not None and age < 3
            return dict(state=self.state if self.state != 'live' or fresh else 'stalled',
                        frame_id=self.frame_id, frame_age_seconds=round(age, 3) if age is not None else None), self.jpeg if fresh else None


session = None
session_lock = threading.Lock()


def local_only(request: Request):
    if request.client is None or request.client.host not in ('127.0.0.1', '::1', 'testclient'):
        raise HTTPException(403, 'Camera controls are available only on this laptop.')
    # Block cross-site browser requests before they can alter or inspect a session.
    origin = request.headers.get('origin')
    from app.config import settings
    if origin and origin not in settings.ALLOWED_ORIGINS:
        raise HTTPException(403, 'Origin not allowed.')


def current(x_camera_session: str = Header(default='')):
    with session_lock:
        active = session
    if active is None or not secrets.compare_digest(active.token, x_camera_session):
        raise HTTPException(401, 'Camera session is not connected.')
    active.last_client = time.monotonic()
    return active


@router.post('/connect', dependencies=[Depends(local_only)])
def connect(config: Connection):
    try:
        address = ipaddress.IPv4Address(config.host)
        if not address.is_private or address.is_loopback or address.is_multicast or address.is_unspecified:
            raise ValueError
    except ValueError:
        raise HTTPException(400, 'Enter the recorder local IPv4 address.')
    global session
    with session_lock:
        if session is not None:
            session.close()
        session = Session(config)
        return {'session': session.token, 'state': 'connecting'}


@router.get('/status', dependencies=[Depends(local_only)])
def status(active: Session = Depends(current)):
    return active.snapshot()[0]


@router.get('/frame', dependencies=[Depends(local_only)])
def frame(active: Session = Depends(current)):
    info, jpeg = active.snapshot()
    if jpeg is None:
        raise HTTPException(503, info['state'])
    return Response(jpeg, media_type='image/jpeg', headers={
        'Cache-Control': 'no-store', 'X-Frame-Id': str(info['frame_id'])})


@router.post('/disconnect', dependencies=[Depends(local_only)])
def disconnect(active: Session = Depends(current)):
    global session
    with session_lock:
        if session is active:
            session = None
    active.close()
    return {'state': 'disconnected'}


def shutdown():
    global session
    with session_lock:
        active, session = session, None
    if active is not None:
        active.close()
