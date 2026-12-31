"""Training-free flicker-pyramid gate for the demo (plain YOLO26n-P2 + gate).

Ported from the thesis repo: research/flicker-check-20261126/flicker_gate.py (gate) and cache_test_gate.py (causal
flicker map, letterbox, forward pass), as used in the 26 Nov frozen test run. Settings are unchanged: a = 1,
T = T90 = 14.424, lag = round(fps / 25) frames, EMA time constant 0.5 s, flicker map at long side 640.

The flicker map needs every decoded frame at the video's own frame rate. The browser only sends 2-8 frames per
second, so this module does not use the browser's JPEG. It opens the same video file on the server, decodes it in
order up to the requested timestamp (updating the flicker map on every frame), and runs the gated model on that
server-decoded frame. Seeking backwards restarts decoding from the first frame.
"""
import hashlib
import logging
import tempfile
import threading
import time
import types
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

logger = logging.getLogger("fire_detector.flicker")

IMG, LONG, TAU_S, TARGET_HZ = 640, 640, 0.5, 25.0
# Shared by all catalog models: no other CUDA work may run while a CUDA graph is being captured.
GPU_LOCK = threading.Lock()
UPLOAD_DIR = Path(tempfile.gettempdir()) / 'fire_demo_uploads'  # videos sent by the browser (app/video_upload.py)
T90 = 14.424218750000001  # research/flicker-check-20261126/flicker_checks.json thresholds.T90


class FlickerPyramidGate(nn.Module):
    def __init__(self, strides, a=1.0, T=T90, fire_class=0):
        super().__init__()
        self.strides = [int(s) for s in strides]
        self.register_buffer('a', torch.full((len(self.strides),), float(a)))
        self.register_buffer('T', torch.tensor(float(T)))
        self.fire_class = fire_class

    def shift(self, fmap, shapes):
        parts = []
        for i, (s, (h, w)) in enumerate(zip(self.strides, shapes)):
            p = F.max_pool2d(F.max_pool2d(fmap, s, s), 3, 1, 1)
            assert p.shape[-2:] == (h, w), (p.shape, h, w, s)
            parts.append((self.a[i] * (2 * (p / self.T).clamp(0, 1) - 1)).flatten(2))
        return torch.cat(parts, -1)


def attach(model, a=1.0, T=T90):
    head = model.model[-1]
    head.flicker_gate = FlickerPyramidGate(head.stride.tolist(), a, T).to(next(model.parameters()).device)
    head.flicker = None
    orig = type(head).forward_head

    def forward_head(self, x, box_head=None, cls_head=None):
        out = orig(self, x, box_head, cls_head)
        if out and self.flicker is not None:
            sh = self.flicker_gate.shift(self.flicker.to(out['scores'].dtype), [xi.shape[-2:] for xi in x])
            fc = self.flicker_gate.fire_class
            out['scores'] = torch.cat([out['scores'][:, :fc], out['scores'][:, fc:fc + 1] + sh, out['scores'][:, fc + 1:]], 1)
        return out

    head.forward_head = types.MethodType(forward_head, head)
    return head


def letterbox(img):
    h, w = img.shape[:2]
    r = IMG / max(h, w)
    nh, nw = round(h * r), round(w * r)
    out = np.full((IMG, IMG, 3), 114, np.uint8)
    top, left = (IMG - nh) // 2, (IMG - nw) // 2
    out[top:top + nh, left:left + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    return out, r, left, top


def letterbox_map(m, H, W):
    r = IMG / max(H, W)
    nh, nw = round(H * r), round(W * r)
    assert m.shape == (nh, nw), (m.shape, nh, nw)
    out = np.zeros((IMG, IMG), np.float32)
    top, left = (IMG - nh) // 2, (IMG - nw) // 2
    out[top:top + nh, left:left + nw] = m
    return out


class VideoFlickerStream:
    """Sequential decoder with the causal flicker map of cache_test_gate.py."""

    def __init__(self, path: Path):
        self.path = path
        self._open()

    def _open(self):
        self.cap = cv2.VideoCapture(str(self.path))
        if not self.cap.isOpened():
            raise RuntimeError(f"Cannot open video {self.path}")
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 25.0
        self.L = max(1, round(self.fps / TARGET_HZ))
        self.alpha = 1.0 / (TAU_S * self.fps)
        self.ring, self.Fm = [], None
        self.frame, self.fmap, self.pts_ms, self.index = None, None, -1.0, -1
        self.given = -1  # last frame index given out by advance_steps

    def _step(self) -> bool:
        ok, frame = self.cap.read()
        if not ok:
            return False
        pts = self.cap.get(cv2.CAP_PROP_POS_MSEC)
        H, W = frame.shape[:2]
        s = LONG / max(H, W)
        g = cv2.cvtColor(cv2.resize(frame, (round(W * s), round(H * s)), interpolation=cv2.INTER_AREA),
                         cv2.COLOR_BGR2GRAY).astype(np.float32)
        self.ring.append(g)
        if len(self.ring) > self.L + 1:
            self.ring.pop(0)
        if len(self.ring) == self.L + 1:
            d = np.abs(g - self.ring[0])
            d = np.clip(d - float(np.median(d)), 0, None)
            self.Fm = d if self.Fm is None else (1 - self.alpha) * self.Fm + self.alpha * d
        self.frame = frame
        self.fmap = self.Fm if self.Fm is not None else np.zeros_like(g)
        self.pts_ms, self.index = pts, self.index + 1
        return True

    def advance_steps(self, ts_ms: float, hz: float = 10.0, window_ms: float = 2000.0):
        """advance_to() for LFG-v1: yields (frame, flicker map, time in s, index, jumped) for about hz frames per
        second up to ts_ms, the last one always included. After a jump, frames more than window_ms before ts_ms only
        feed the flicker map. jumped is True on the first frame after a seek."""
        half, stride = 500.0 / self.fps, max(1, round(self.fps / hz))
        jumped = self.frame is None or ts_ms - self.pts_ms > window_ms
        if self.frame is not None and ts_ms + half < self.pts_ms:
            self.cap.release()
            self._open()
            jumped = True
        if self.frame is None and not self._step():
            raise RuntimeError(f"Video {self.path.name} has no frames")
        while True:
            cur = (self.frame, self.fmap, self.pts_ms / 1000.0, self.index)
            more = self.pts_ms + half <= ts_ms and self._step()
            # cur[3] == self.given: already used for the previous request
            if not more or (cur[3] % stride == 0 and cur[3] != self.given and cur[2] * 1000.0 >= ts_ms - window_ms):
                self.given = cur[3]
                yield (*cur, jumped)
                jumped = False
            if not more:
                return

    def advance_to(self, ts_ms: float):
        """Decode up to the last frame whose timestamp is <= ts_ms (at least one frame)."""
        half = 500.0 / self.fps  # pick the nearest frame, not the one before
        if self.frame is not None and ts_ms + half < self.pts_ms:
            self.cap.release()
            self._open()
        if self.frame is None and not self._step():
            raise RuntimeError(f"Video {self.path.name} has no frames")
        while self.pts_ms + half <= ts_ms:
            if not self._step():
                break
        return self.frame, self.fmap


def _load_with_code(path: str, code_dir: Optional[str]):
    """Load a checkpoint, putting its own model code first on sys.path and dropping same-named modules
    (the demo's model_code/src_coattention.py differs from the fair-study one)."""
    import importlib, sys
    from ultralytics.nn.tasks import load_checkpoint
    if code_dir and Path(code_dir).is_dir():
        names = {q.stem for q in Path(code_dir).glob('*.py')}
        for n in list(sys.modules):
            if n.split('.')[0] in names:
                del sys.modules[n]
        if code_dir in sys.path:
            sys.path.remove(code_dir)
        sys.path.insert(0, code_dir)
        importlib.invalidate_caches()
    m, _ = load_checkpoint(str(path), device='cpu', inplace=False, fuse=False)
    return m


class CatalogDetector:
    """One catalog model, run with the thesis pipeline (letterbox 640, pad 114, FP32).

    Video files found in video_dir are decoded on the server so the flicker map sees every frame; the gate is
    applied only for gate entries. Other inputs (images, webcam, other videos) run on the uploaded frame with
    the gate inactive. End-to-end heads keep their top-300 output; NMS heads use conf 0.001, IoU 0.7, max_det 300
    (fair study settings).
    """

    def __init__(self, entry: dict, video_dir: str, device: str, T: float = T90):
        self.entry = entry
        self.video_dir = Path(video_dir) if video_dir else None
        self.device = torch.device(device)
        m = _load_with_code(entry['path'], entry.get('code_dir'))
        self.model = m.to(self.device).float().eval()
        self.head = self.model.model[-1]
        self.gate = bool(entry.get('gate'))
        self.screens = None  # set for LFG-v1: its alarm uses the screen filter
        if self.gate:
            assert self.model.names[0] in ('fire', 'flame'), self.model.names
            if entry.get('lfg'):
                from app.learned_gate import attach_learned
                from app.two_tier import ScreenFilter, screen_weights
                g = torch.load(entry['lfg'], map_location='cpu', weights_only=True)
                h = hashlib.sha256(Path(entry['path']).read_bytes()).hexdigest()
                if g['checkpoint_sha256'] != h:
                    raise RuntimeError(f"{entry['lfg']} belongs to another detector checkpoint")
                attach_learned(self.model, g['state_dict'])
                self.screens = ScreenFilter(screen_weights(), self.device)
                self.screens.detect(np.zeros((360, 640, 3), np.uint8))  # slow first call now, not at the first fire box
            else:
                attach(self.model, a=1.0, T=T)
        self.end2end = bool(getattr(self.head, 'end2end', False))
        self.names = {int(k): ('fire' if str(v).lower() == 'flame' else str(v)) for k, v in self.model.names.items()}
        self._streams = {}
        self._lock = GPU_LOCK
        self.graph = None
        if self.screens is not None and self.device.type == 'cuda':
            try:
                with GPU_LOCK:
                    self._capture()
            except Exception as e:  # slower, same output
                logger.warning("CUDA graph not available, running LFG-v1 without it: %s", e)
                self.graph = None

    @torch.no_grad()
    def _capture(self):
        """LFG-v1 runs several frames per request. As in the thesis vms_demo.py, everything before the end-to-end top-k
        is captured once as a CUDA graph and replayed per frame: same kernels, same output, less overhead."""
        self.x_static = torch.zeros(1, 3, IMG, IMG, device=self.device)
        self.f_static = torch.zeros(1, 1, IMG, IMG, device=self.device)
        self.post = self.head.postprocess
        self.head.flicker = self.f_static
        self.head.postprocess = lambda p: p
        try:
            s = torch.cuda.Stream()
            s.wait_stream(torch.cuda.current_stream())
            with torch.cuda.stream(s):
                for _ in range(3):
                    self.model(self.x_static)
            torch.cuda.current_stream().wait_stream(s)
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph):
                self.raw_static = self.model(self.x_static)[0]
            self.graph = graph
        finally:
            self.head.postprocess = self.post
            self.head.flicker = None

    def has_video(self, name: Optional[str]) -> bool:
        return self._video_path(name) is not None

    def _video_path(self, name: Optional[str]) -> Optional[Path]:
        if not name:
            return None
        for d in (UPLOAD_DIR, self.video_dir):
            if d is not None and (d / Path(name).name).is_file():
                return d / Path(name).name
        return None

    def close_streams(self) -> None:
        with self._lock:
            for st in self._streams.values():
                st.cap.release()
            self._streams.clear()

    def _stream(self, video_name: str) -> 'VideoFlickerStream':
        name = Path(video_name).name
        if name not in self._streams:
            self._streams[name] = VideoFlickerStream(self._video_path(name))
        return self._streams[name]

    def infer_video_steps(self, video_name: str, ts_ms: float, conf: float):
        """LFG-v1 on every sampled frame since the last request. Returns infer_video()'s tuple for the last frame plus
        the steps for the two-tier alarm (boxes in pixels, before and after the screen filter)."""
        steps = []
        with self._lock:
            st, total = self._stream(video_name), 0.0
            for frame, fmap, t, idx, jumped in st.advance_steps(ts_ms):
                if jumped:
                    self.screens.reset()
                d, ms, r, left, top, W, H = self._forward(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), fmap)
                total += ms
                px = [[x1 * W, y1 * H, x2 * W, y2 * H, c, k]
                      for k, c, (x1, y1, x2, y2) in self._rows(d, 0.05, r, left, top, W, H)]
                steps.append(dict(t=t, w=W, h=H, raw=px, kept=self.screens(t, frame, px)))
        return self._rows(d, conf, r, left, top, W, H), total / len(steps), W, H, idx, steps

    def _forward(self, rgb, fmap=None):
        H, W = rgb.shape[:2]
        lb, r, left, top = letterbox(rgb)
        x = torch.from_numpy(np.ascontiguousarray(lb.transpose(2, 0, 1))).float().div(255)[None].to(self.device)
        if self.gate and fmap is not None:
            self.head.flicker = torch.from_numpy(letterbox_map(fmap, H, W))[None, None].to(self.device)
        t0 = time.perf_counter()
        if self.graph is not None and fmap is not None:
            with torch.no_grad():
                self.x_static.copy_(x)
                self.f_static.copy_(self.head.flicker)
                self.head.flicker = None
                self.graph.replay()
                d = self.post(self.raw_static).float().cpu()[0]
            return d, (time.perf_counter() - t0) * 1000.0, r, left, top, W, H
        try:
            with torch.no_grad():
                pred = self.model(x)
                pred = pred[0] if isinstance(pred, (list, tuple)) else pred
                if self.end2end:
                    d = pred.float().cpu()[0]
                else:
                    from ultralytics.utils.nms import non_max_suppression
                    d = non_max_suppression(pred, conf_thres=0.001, iou_thres=0.7, max_det=300)[0].float().cpu()
        finally:
            if self.gate:
                self.head.flicker = None
        return d, (time.perf_counter() - t0) * 1000.0, r, left, top, W, H

    @staticmethod
    def _rows(d, conf, r, left, top, W, H):
        out = []
        for x1, y1, x2, y2, c, k in d.tolist():
            if c < conf:
                continue
            out.append((int(k), float(c), [min(max((x1 - left) / r, 0), W) / W, min(max((y1 - top) / r, 0), H) / H,
                                           min(max((x2 - left) / r, 0), W) / W, min(max((y2 - top) / r, 0), H) / H]))
        return out

    def infer_video(self, video_name: str, ts_ms: float, conf: float):
        with self._lock:
            st = self._stream(video_name)
            frame, fmap = st.advance_to(ts_ms)
            d, ms, r, left, top, W, H = self._forward(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), fmap)
            idx = st.index
        return self._rows(d, conf, r, left, top, W, H), ms, W, H, idx

    def infer_image(self, image, conf: float):
        from PIL import ImageOps
        rgb = np.asarray(ImageOps.exif_transpose(image).convert('RGB'))
        with self._lock:
            d, ms, r, left, top, W, H = self._forward(rgb, None)
        return self._rows(d, conf, r, left, top, W, H), ms
