# Local home-camera connection

This source supports live camera preview and per-frame fire detection.
Existing image/video/webcam modes remain available. Network-camera frames are
fed to the same fire-alert tracker as webcam frames (start / continue / confirm
policy from `/api/model/status`), so confirmed alerts appear in the session alert
list and can trigger the e-mail alert when signed in.

## Selected model

The model is whatever `backend/.env` `MODEL_PATH` selects (or the catalog model
chosen in the settings panel). The camera source has no model of its own.
Inference uses the backend's normal `/api/infer/image` path at input size 640.
The flicker gate is not applied to network-camera frames.

## Recorder defaults (example address; change it to your own)

- Local address: `192.168.1.10`; RTSP port: `554`.
- Demo channel: `2`, main stream (`stream=0`).
- A standalone authenticated test received 1920 x 1080 video; the user confirmed
  correct colors. The browser integration needs a separate authenticated check.
- VMS cloud viewing is not used by the demo.

## Start

Backend terminal (from `fire-detection-demo/backend`):

```powershell
python -m pip install -r requirements.txt
python run.py
```

Frontend terminal (from `fire-detection-demo/frontend`):

```powershell
npm ci
npm run dev -- --host 127.0.0.1 --strictPort
```

Open `http://127.0.0.1:5173`, select **Camera nhà (IP)**, enter the recorder
password and click **Kết nối**. Defaults are the address above, user `admin`,
channel 2. Verify that the model is ready and leave **Nhận diện lửa** checked to
run detection. If the checkpoint is absent in another checkout, copy it into
`backend/weights/` and set `MODEL_PATH` in `.env` before starting.

Use **Ngắt kết nối** before reconnecting or entering corrected credentials.
Switching source also closes the camera session. Closing the browser releases
the session best-effort; an abandoned session expires after 60 seconds without
requests. Stop both terminal processes when finished.

## Behavior and limitations

- The backend listens on localhost. Camera routes accept only local clients and
  configured browser origins; frame/status/disconnect require a session token.
- Passwords are sent in the POST body to the local backend and retained only in
  memory. They are not stored in configuration, browser storage, or query strings.
- The decoder receives credentials through stdin, not command-line arguments.
  Its stderr is discarded because native decoder errors can include stream URLs.
- A continuously decoded stream publishes JPEG frames at up to 8 fps. The browser
  polls sequentially at up to 4 fps, dropping intermediate frames. This is a
  preview, not a measured sensor-to-display latency benchmark.
- When recognition is enabled, each JPEG is sent once to the real inference API.
  The image and its returned boxes are displayed together. Inference requests do
  not overlap; intermediate camera frames are dropped. Turning recognition off
  cancels the request and clears its boxes without disconnecting the camera.
- A frame whose host age plus processing time exceeds three seconds is discarded.
- After three seconds without a newly decoded frame, old images are not served
  as live. The browser clears the preview on a stalled/disconnected status.
- An initial failed connection is not retried automatically. After a working
  stream drops, reconnect attempts are bounded; thirty seconds of continuous
  frames resets the retry budget.
- No video or snapshots are saved. No camera/recorder settings are modified.
- The worker follows Xiongmai's documented RTSP format:
  https://www.xiongmaitech.com/service/problem_info/140/39

## Verification

```powershell
# backend directory; mocked tests do not contact the physical recorder
python -m pytest tests/test_camera.py -q
# frontend directory
npm run build
npm run lint
```

Six backend tests cover session authorization, fresh frames, stale-frame
rejection, cross-origin requests, public-address rejection and no automatic
retry after an initial decoder failure. The frontend build passes. Live browser
authentication and a real network-drop rehearsal are still required.
