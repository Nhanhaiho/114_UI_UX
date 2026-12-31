"""Camera safety and freshness tests; never connect to the physical recorder."""
import io
import threading
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app import camera


def session_stub():
    active = camera.Session.__new__(camera.Session)
    active.token = 'test-token'
    active.lock = threading.Lock()
    active.state = 'live'
    active.jpeg = b'jpeg-test'
    active.frame_id = 7
    active.received = time.monotonic()
    active.last_client = time.monotonic()
    return active


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.old_session = camera.session
        camera.session = None
        app = FastAPI()
        app.include_router(camera.router)
        self.client = TestClient(app)

    def tearDown(self):
        camera.session = self.old_session

    def test_frame_requires_session_secret(self):
        camera.session = session_stub()
        for headers in ({}, {'X-Camera-Session': 'wrong'}):
            self.assertEqual(self.client.get('/api/camera/frame', headers=headers).status_code, 401)

    def test_fresh_jpeg_has_no_store_header(self):
        camera.session = session_stub()
        response = self.client.get('/api/camera/frame', headers={'X-Camera-Session': 'test-token'})
        self.assertEqual(response.content, b'jpeg-test')
        self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_stale_frame_is_not_served_as_live(self):
        camera.session = session_stub()
        camera.session.received -= 4
        headers = {'X-Camera-Session': 'test-token'}
        self.assertEqual(self.client.get('/api/camera/status', headers=headers).json()['state'], 'stalled')
        self.assertEqual(self.client.get('/api/camera/frame', headers=headers).status_code, 503)

    def test_external_origin_cannot_replace_camera_session(self):
        response = self.client.post('/api/camera/connect', headers={'Origin': 'https://example.com'},
                                    json={'password': 'sentinel-password'})
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(camera.session)
        self.assertNotIn('sentinel-password', response.text)

    def test_public_target_is_rejected(self):
        response = self.client.post('/api/camera/connect', json={
            'host': '8.8.8.8', 'password': 'sentinel-password'})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('sentinel-password', response.text)

    def test_initial_decode_failure_does_not_retry_login(self):
        class FailedDecoder:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO()
            def poll(self): return 2
            def wait(self, timeout): return 2

        with patch.object(camera.subprocess, 'Popen', return_value=FailedDecoder()) as spawn:
            active = camera.Session(camera.Connection(password='sentinel-password'))
            active.thread.join(timeout=2)
            self.assertFalse(active.thread.is_alive())
            self.assertEqual(spawn.call_count, 1)
            self.assertEqual(active.snapshot()[0]['state'], 'disconnected')
            self.assertNotIn('sentinel-password', repr(spawn.call_args))


if __name__ == '__main__':
    unittest.main()
