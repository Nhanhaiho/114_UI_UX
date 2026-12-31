"""On-screen box steadying only: the owner's GraceTracker, restored from stash@{0} (backend/app/detector.py,
TrackItem and GraceTracker). It never decides an alarm; the alarm is app/alarm_rule.py (thesis rule R) on the raw
detections.

Changes from the stash, nothing else:
  - works on plain dicts (class_id, class_name, confidence, box) instead of DetectionItem;
  - the output has no track_id (track IDs churn into the hundreds on one steady fire: ui-tracker-test-20261128);
  - no overlap removal (NMS) before or after it.

Thresholds (DisplayManager): start a track at the slider value c, keep it at c x 0.08 / 0.15, grace 1.5 s, IoU 0.20,
EMA 0.70. This is the ratio of the stash defaults (0.15 / 0.08) and the "O" grid of ui-tracker-test-20261128.
"""
from __future__ import annotations

import threading
import time
from typing import Dict, List, Optional

import numpy as np

KEEP_RATIO = 0.08 / 0.15
GRACE_S = 1.5


class TrackItem:
    def __init__(self, track_id: int, box: List[float], timestamp_s: float, conf: float, class_id: int, class_name: str):
        self.track_id = track_id
        self.box = box  # [x1, y1, x2, y2] in [0, 1]
        self.last_seen_t = timestamp_s
        self.conf = conf
        self.class_id = class_id
        self.class_name = class_name
        self.hits = 1
        self.misses = 0


class GraceTracker:
    """Grace-period tracker with start (high) and keep (low) thresholds; display only."""

    def __init__(self, grace_sec: float = GRACE_S, high_conf: float = 0.15, low_conf: float = 0.08,
                 iou_thresh: float = 0.20, smoothing_alpha: float = 0.70):
        self.grace_sec = grace_sec
        self.high_conf = high_conf
        self.low_conf = low_conf
        self.iou_thresh = iou_thresh
        self.alpha = smoothing_alpha
        self.next_id = 1
        self.tracks: List[TrackItem] = []
        self.last_timestamp_s: Optional[float] = None
        self.generation_id: Optional[int] = None
        self.last_update_wall_time = time.time()

    def reset(self):
        self.tracks = []
        self.next_id = 1
        self.last_timestamp_s = None
        self.generation_id = None
        self.last_update_wall_time = time.time()

    @staticmethod
    def calc_iou(bA: List[float], bB: List[float]) -> float:
        xA, yA = max(bA[0], bB[0]), max(bA[1], bB[1])
        xB, yB = min(bA[2], bB[2]), min(bA[3], bB[3])
        inter = max(0.0, xB - xA) * max(0.0, yB - yA)
        areaA = (bA[2] - bA[0]) * (bA[3] - bA[1])
        areaB = (bB[2] - bB[0]) * (bB[3] - bB[1])
        union = areaA + areaB - inter
        return inter / union if union > 0 else 0.0

    def update(self, detections: List[dict], timestamp_s: float, gen_id: Optional[int] = None,
               high_conf: Optional[float] = None) -> List[dict]:
        self.last_update_wall_time = time.time()
        effective_high = high_conf if high_conf is not None else self.high_conf

        # Reset if generation changed or video scrubbed backwards/forwards
        if gen_id is not None and self.generation_id is not None and gen_id != self.generation_id:
            self.reset()
        self.generation_id = gen_id

        if self.last_timestamp_s is not None and (
            timestamp_s < self.last_timestamp_s - 0.5 or timestamp_s > self.last_timestamp_s + 10.0
        ):
            self.reset()
        self.last_timestamp_s = timestamp_s

        candidates = [d for d in detections if d["confidence"] >= self.low_conf]

        matched_tracks = set()
        matched_dets = set()
        new_tracks: List[TrackItem] = []

        # 1. Match candidates with existing tracks
        if self.tracks and candidates:
            ious = np.zeros((len(self.tracks), len(candidates)), dtype=np.float32)
            for t_idx, trk in enumerate(self.tracks):
                for d_idx, det in enumerate(candidates):
                    if trk.class_id == det["class_id"]:
                        ious[t_idx, d_idx] = self.calc_iou(trk.box, det["box"])

            while True:
                max_val = float(np.max(ious)) if ious.size > 0 else 0.0
                if max_val < self.iou_thresh:
                    break
                t_idx, d_idx = np.unravel_index(np.argmax(ious), ious.shape)
                if t_idx in matched_tracks or d_idx in matched_dets:
                    ious[t_idx, d_idx] = 0.0
                    continue

                matched_tracks.add(t_idx)
                matched_dets.add(d_idx)
                ious[t_idx, :] = 0.0
                ious[:, d_idx] = 0.0

                det = candidates[d_idx]
                trk = self.tracks[t_idx]
                trk.box = [self.alpha * det["box"][k] + (1.0 - self.alpha) * trk.box[k] for k in range(4)]
                trk.last_seen_t = timestamp_s
                trk.conf = det["confidence"]
                trk.hits += 1
                trk.misses = 0
                new_tracks.append(trk)

        # 2. Bridge active tracks within grace period
        for t_idx, trk in enumerate(self.tracks):
            if t_idx not in matched_tracks:
                elapsed = timestamp_s - trk.last_seen_t
                if 0.0 <= elapsed <= self.grace_sec:
                    trk.misses += 1
                    decay_ratio = 1.0 - (elapsed / self.grace_sec) * 0.25
                    trk.conf = max(0.05, trk.conf * decay_ratio)
                    new_tracks.append(trk)

        # 3. Create new tracks only for candidates with confidence >= effective_high
        for d_idx, det in enumerate(candidates):
            if d_idx not in matched_dets and det["confidence"] >= effective_high:
                new_tracks.append(TrackItem(self.next_id, det["box"], timestamp_s, det["confidence"],
                                            det["class_id"], det["class_name"]))
                self.next_id += 1

        self.tracks = new_tracks
        return [dict(class_id=t.class_id, class_name=t.class_name, confidence=round(t.conf, 4),
                     box=[round(c, 4) for c in t.box]) for t in self.tracks]


class DisplayManager:
    """One GraceTracker per session. The slider value c sets start = c and keep = c x 0.08 / 0.15."""

    def __init__(self):
        self._t: Dict[str, GraceTracker] = {}
        self._lock = threading.Lock()

    def reset_session(self, session_id: str) -> None:
        with self._lock:
            self._t.pop(session_id, None)

    def reset_all(self) -> None:
        with self._lock:
            self._t.clear()

    def update(self, session_id: str, detections: List[dict], t_s: float, gen_id: Optional[int], slider: float) -> List[dict]:
        with self._lock:
            trk = self._t.setdefault(session_id, GraceTracker())
            trk.low_conf = slider * KEEP_RATIO
            return trk.update(detections, t_s, gen_id, high_conf=slider)
