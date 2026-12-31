"""The final system's alarm: two tiers, screen filter and 35% location matching (SC-35).

AlarmLogic and ScreenFilter are copied from the thesis repo, src/fire_warning/vms_demo.py (LFG-v1 settings), and
tests/test_two_tier.py checks them against that file.
  - suspect tier (amber, no alarm, no e-mail): 0.40 / 0.30 / 0.5 s / 1.5 s on the raw detections;
  - fire alarm (red): 0.60 / 0.30 / 1.0 s / 1.5 s with SC-35, on the fire boxes left after the screen filter.

Used only for LFG-v1 on video files decoded on the server. Difference from vms_demo.py: the detector and the alarm run
on about 10 frames per second instead of every frame. The flicker map still sees every frame.
"""
from __future__ import annotations

import math
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from app.alarm_rule import MAX_EPISODES_KEPT, SEEK_BACK_S, SEEK_FORWARD_S, Episode, Policy

SUSPECT = dict(high=0.40, low=0.30, confirm=0.5, grace=1.5)
DANGER = dict(high=0.60, low=0.30, confirm=1.0, grace=1.5, location_ratio=0.35)
SOURCE = "thesis repo src/fire_warning/vms_demo.py (LFG-v1, two-tier alarm, screen filter, SC-35)"


def danger_policy(arm: str) -> Policy:
    return Policy(DANGER["high"], DANGER["low"], DANGER["confirm"], DANGER["grace"], True, SOURCE, arm, True,
                  two_tier=dict(suspect=SUSPECT, location_ratio=DANGER["location_ratio"], screen_filter=True))


def _geometry(box):
    x1, y1, x2, y2 = box[:4]
    return (x1 + x2) / 2, (y1 + y2) / 2, math.hypot(x2 - x1, y2 - y1)


class AlarmLogic:
    """Boxes are [x1, y1, x2, y2, confidence, class] in pixels; class 0 is fire."""

    def __init__(self, high, low, confirm, grace, location_ratio=None):
        self.p = dict(high=high, low=low, confirm=confirm, grace=grace)
        self.location_ratio = location_ratio
        self.reset()

    def reset(self):
        self.active, self.last_seen, self.start, self.hit_bins = False, None, None, []

    def _confirmed(self, t, current):
        # Each quarter-second needs a hit near the SAME current box. Do not
        # chain matches between adjacent frames, which would allow drift.
        count = int(self.p['confirm'] / 0.25)
        if not count:
            return True
        bins = {}
        for ts, points in self.hit_bins:
            if 0 <= t - ts < count * 0.25:
                bins.setdefault(int((t - ts) / 0.25), []).extend(points)
        if len(bins) != count:
            return False
        if self.location_ratio is None:
            return True
        for x, y, diag in current:
            if all(any(math.hypot(x - u, y - v) <= self.location_ratio * max(diag, other)
                       for u, v, other in points) for points in bins.values()):
                return True
        return False

    def step(self, t, dets):
        """Return (event, shown): event is 'start', 'end' or None; shown are fire boxes >= low while active."""
        p, event = self.p, None
        fire = [b for b in dets if b[5] == 0]
        fresh = [b for b in fire if b[4] >= p['high']]
        seen = [b for b in fire if b[4] >= p['low']]
        self.hit_bins = [(ts, pts) for ts, pts in self.hit_bins if t - ts < p['confirm']]
        if fresh:
            current = [_geometry(b) for b in fresh] if self.location_ratio is not None else []
            self.hit_bins.append((t, current))
            if not self.active and self._confirmed(t, current):
                self.active, self.start, self.last_seen, event = True, t, t, 'start'
        shown = []
        if self.active:
            if seen:
                self.last_seen, shown = t, seen
            elif t - self.last_seen > p['grace']:
                self.active, event = False, 'end'
        return event, shown


class ScreenFilter:
    """A stock COCO detector (tv 62, laptop 63, cell phone 67; conf 0.25; 640 px) runs on a frame only when it has a
    fire box >= low, at most once per step seconds. Fire boxes whose centre lies inside a screen box are dropped."""
    CLASSES, CONF, LOW, STEP = [62, 63, 67], 0.25, 0.20, 0.5

    def __init__(self, weights, device):
        from ultralytics import YOLO
        self.model, self.device = YOLO(str(weights)), device
        self.half = str(device).startswith('cuda')
        self.reset()

    def reset(self):
        self.last_t, self.boxes, self.checks = -1e9, [], 0

    def detect(self, frame):
        r = self.model.predict(frame, conf=self.CONF, imgsz=640, half=self.half, device=self.device, verbose=False,
                               classes=self.CLASSES)[0]
        return [[float(v) for v in b] for b in r.boxes.xyxy.cpu().numpy()]

    def __call__(self, t, frame, dets, fire_cls=0):
        if any(b[5] == fire_cls and b[4] >= self.LOW for b in dets) and t - self.last_t >= self.STEP:
            self.boxes, self.last_t = self.detect(frame), t
            self.checks += 1
        if not self.boxes:
            return dets
        return [b for b in dets if b[5] != fire_cls or not any(
            s[0] <= (b[0] + b[2]) / 2 <= s[2] and s[1] <= (b[1] + b[3]) / 2 <= s[3] for s in self.boxes)]


class _Session:
    def __init__(self):
        self.suspect, self.danger = AlarmLogic(**SUSPECT), AlarmLogic(**DANGER)
        self.last_t: Optional[float] = None
        self.episodes: List[Episode] = []


class TwoTierManager:
    """Per-session alarm state, in the shape of AlarmManager's state plus 'suspect'.
    `on_start(session_id, episode, frame_info)` is called once when a red alarm starts (e-mail), never for suspect."""

    def __init__(self, on_start: Optional[Callable] = None):
        self.on_start = on_start
        self._sessions: Dict[str, _Session] = {}
        self._lock = threading.Lock()
        self._n = 0

    def reset_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def reset_all(self) -> None:
        with self._lock:
            self._sessions.clear()

    def process(self, session_id: str, steps: List[dict], policy: Policy, frame_info: Optional[dict] = None) -> dict:
        """steps, oldest first: dicts t (s), w, h (pixels), raw (all boxes), kept (boxes left by the screen filter)."""
        started: List[Episode] = []
        with self._lock:
            s = self._sessions.setdefault(session_id, _Session())
            for st in steps:
                t = st["t"]
                if s.last_t is not None:
                    dt = t - s.last_t
                    if dt < -SEEK_BACK_S or dt > SEEK_FORWARD_S:  # seek: close the open episode, start again
                        if s.danger.active:
                            s.episodes[-1].end_s = s.danger.last_seen
                        s.suspect.reset(); s.danger.reset()
                    elif dt <= 0:
                        continue
                s.last_t = t
                s.suspect.step(t, st["raw"])
                event, shown = s.danger.step(t, st["kept"])
                if event == "start":
                    self._n += 1
                    eid = f"ep-{int(time.time() * 1000)}-{self._n}"
                    s.episodes.append(Episode(eid, f"{session_id}_{eid}", t))
                    del s.episodes[:-MAX_EPISODES_KEPT]
                    started.append(s.episodes[-1])
                elif event == "end":
                    s.episodes[-1].end_s = s.danger.last_seen
                if shown:
                    best, ep = max(shown, key=lambda b: b[4]), s.episodes[-1]
                    if best[4] >= ep.max_confidence:
                        ep.max_confidence = best[4]
                        ep.box = [best[0] / st["w"], best[1] / st["h"], best[2] / st["w"], best[3] / st["h"]]
            cur = s.episodes[-1] if s.danger.active else None
            state = dict(active=cur is not None, started=bool(started), skipped_frame=False,
                         episode_id=cur.episode_id if cur else None, policy=policy.as_dict(),
                         episodes=[e.as_dict() for e in s.episodes],
                         suspect=dict(active=s.suspect.active,
                                      start_ms=round(s.suspect.start * 1000.0, 1) if s.suspect.active else None))
        if self.on_start is not None:
            for ep in started:
                self.on_start(session_id, ep, frame_info or {})
        return state


def screen_weights() -> Path:
    from app.model_catalog import THESIS
    local = THESIS / "research/home-fire-challenger-20261023/verification-assets/yolo26m.pt"
    return local if local.is_file() else Path("yolo26m.pt")  # Ultralytics downloads the stock weights on first use
