"""Isolated RTSP decoder. Credentials arrive over stdin, never command arguments."""
import json
import os
import struct
import sys
from urllib.parse import quote


def main():
    os.environ['OPENCV_LOG_LEVEL'] = 'SILENT'
    os.environ['OPENCV_FFMPEG_LOGLEVEL'] = '-8'
    os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = 'rtsp_transport;tcp'
    import cv2

    config = json.loads(sys.stdin.readline())
    url = (f"rtsp://{config['host']}:{config['port']}/user="
           + quote(config['username'], safe='') + '&password='
           + quote(config['password'], safe='')
           + f"&channel={config['channel']}&stream={config['stream']}.sdp?")
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG, [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 10000,
        cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
    del url, config
    try:
        if not cap.isOpened():
            return 2
        # Decode continuously; publish at most 8 fps, without accumulating a queue.
        import time
        last = 0.0
        while True:
            ok, frame = cap.read()
            if not ok:
                return 3
            now = time.monotonic()
            if now - last < 0.125:
                continue
            last = now
            ok, jpeg = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not ok:
                return 4
            payload = jpeg.tobytes()
            sys.stdout.buffer.write(struct.pack('!I', len(payload)) + payload)
            sys.stdout.buffer.flush()
    finally:
        cap.release()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        # Raw decoder exceptions can contain the credential-bearing RTSP URL.
        sys.exit(5)
