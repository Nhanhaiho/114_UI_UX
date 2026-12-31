"""Alarm decision of the demo: the thesis rule R, one place for video, webcam and network camera.

R is `episodes()` of research/home-videos-split-20261117/video-stage/replay.py (SHA in alarm_policies.json),
rewritten to take one frame at a time. For a fixed sequence of frames it gives the same episodes as the original
(backend/tests/test_alarm_rule.py checks this on the thesis development caches):
  - a frame is "fresh" if a fire box has confidence >= high; fresh frame times are kept as hits;
  - an episode starts on a fresh frame when no episode is active and, if confirm > 0, the hits within the
    previous `confirm` seconds cover every 0.25 s bin;
  - while active, a frame with a fire box >= low sets last_seen; the episode ends at last_seen on the first
    frame that has none and comes more than `grace` seconds after last_seen.

R must see the raw detector output (every box >= the inference floor), never the boxes drawn on screen.

Streaming additions, outside the thesis rule (they never trigger on a monotonic stream without jumps):
  - a frame more than 0.5 s older than the last one (a seek back) resets the session; a frame up to 0.5 s older,
    or with the same time, is a late duplicate and is ignored;
  - a frame more than 10 s after the last one (a seek forward) resets the session;
  - a change of policy (model switch, or gate applied / not applied) resets the session.
  A reset closes the active episode at its last_seen time.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

POLICY_FILE = Path(__file__).with_name("alarm_policies.json")
BIN_S = 0.25
SEEK_BACK_S, SEEK_FORWARD_S = 0.5, 10.0
MAX_EPISODES_KEPT = 50


def load_policy_file(path: Path = POLICY_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


POLICIES = load_policy_file()


@dataclass(frozen=True)
class Policy:
    high: float
    low: float
    confirm: float
    grace: float
    documented: bool
    source: str
    arm: Optional[str]
    gate_applied: bool
    two_tier: Optional[dict] = None  # LFG-v1 only (app/two_tier.py)

    @property
    def key(self):
        return (self.high, self.low, self.confirm, self.grace, self.arm, self.gate_applied)

    def as_dict(self) -> dict:
        d = dict(high=self.high, low=self.low, confirm_s=self.confirm, grace_s=self.grace,
                 documented=self.documented, source=self.source, arm=self.arm, gate_applied=self.gate_applied)
        return dict(d, two_tier=self.two_tier) if self.two_tier else d


def arm_for_catalog_key(key: Optional[str]) -> Optional[str]:
    if not key:
        return None
    base = key[:-5] if key.endswith("_gate") else key
    return POLICIES["catalog_arm"].get(base)


def arm_for_checkpoint_sha(sha: Optional[str]) -> Optional[str]:
    for arm, a in POLICIES["arms"].items():
        if sha and a["checkpoint_sha256"] == sha:
            return arm
    return None


def resolve_policy(arm: Optional[str], gate_applied: bool, checkpoint_sha: Optional[str] = None) -> Policy:
    """Policy for one arm and gate state. Unknown arm, or a checkpoint whose SHA is not the arm's: fallback."""
    grace = float(POLICIES["grace"])
    a = POLICIES["arms"].get(arm) if arm else None
    if a is not None and checkpoint_sha is not None and checkpoint_sha != a["checkpoint_sha256"]:
        a = None
    if a is None:
        p = POLICIES["fallback"]
        return Policy(p["high"], p["low"], p["confirm"], grace, False, p["source"], arm, gate_applied)
    p = a["gate_on" if gate_applied else "gate_off"]
    return Policy(p["high"], p["low"], p["confirm"], grace, True, p["source"], arm, gate_applied)


class EpisodeRule:
    """replay.py episodes(), one frame at a time."""

    def __init__(self, high: float, low: float, confirm: float, grace: float):
        self.p = dict(high=high, low=low, confirm=confirm, grace=grace)
        self.active, self.last_seen, self.start = False, None, None
        self.hit_bins: List[float] = []
        self.last_t: Optional[float] = None

    def step(self, t: float, fire_confs: List[float]):
        """Feed one frame (time in s, confidences of its fire boxes). Returns ('start', t), ('end', (s, e)) or None."""
        p = self.p
        self.last_t = t
        fresh = any(c >= p["high"] for c in fire_confs)
        seen = any(c >= p["low"] for c in fire_confs)
        event = None
        if fresh:
            self.hit_bins.append(t)
        # hits older than `confirm` never count again (time only moves forward here)
        self.hit_bins = [x for x in self.hit_bins if t - x <= p["confirm"] + BIN_S]
        if not self.active and fresh:
            if p["confirm"] == 0:
                ok = True
            else:
                bins = {int((t - x) / BIN_S) for x in self.hit_bins if 0 <= t - x <= p["confirm"]}
                ok = all(k in bins for k in range(int(p["confirm"] / BIN_S)))
            if ok:
                self.active, self.start, self.last_seen = True, t, t
                event = ("start", t)
        if self.active:
            if seen:
                self.last_seen = t
            elif t - self.last_seen > p["grace"]:
                self.active = False
                event = ("end", (self.start, self.last_seen))
        return event

    def finish(self, at_last_frame: bool = True):
        """Close an active episode. replay.py closes it at the last frame time (at_last_frame); a reset closes it
        at last_seen."""
        if not self.active:
            return None
        self.active = False
        return (self.start, self.last_t if at_last_frame else self.last_seen)


def run_episodes(pts: List[float], frames: List[List[float]], high, low, confirm, grace):
    """Whole-sequence helper with replay.py's output: list of (start, end)."""
    r, eps = EpisodeRule(high, low, confirm, grace), []
    for t, confs in zip(pts, frames):
        ev = r.step(t, confs)
        if ev and ev[0] == "end":
            eps.append(ev[1])
    last = r.finish(at_last_frame=True)
    if last:
        eps.append(last)
    return eps


@dataclass
class Episode:
    episode_id: str
    event_id: str
    start_s: float
    end_s: Optional[float] = None
    max_confidence: float = 0.0
    box: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])

    def as_dict(self) -> dict:
        return dict(episode_id=self.episode_id, event_id=self.event_id, start_ms=round(self.start_s * 1000.0, 1),
                    end_ms=None if self.end_s is None else round(self.end_s * 1000.0, 1),
                    max_confidence=round(self.max_confidence, 4), box=[round(v, 4) for v in self.box])


class _Session:
    def __init__(self, policy: Policy):
        self.policy = policy
        self.rule = EpisodeRule(policy.high, policy.low, policy.confirm, policy.grace)
        self.episodes: List[Episode] = []

    @property
    def current(self) -> Optional[Episode]:
        return self.episodes[-1] if self.episodes and self.episodes[-1].end_s is None else None


class AlarmManager:
    """Per-session R. `on_start(session_id, episode, frame_info)` is called once when an episode starts (e-mail)."""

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

    def end_of_stream(self, session_id: str) -> List[tuple]:
        """Close the session as replay.py does at the last frame; returns all its episodes as (start, end)."""
        with self._lock:
            s = self._sessions.pop(session_id, None)
            if s is None:
                return []
            last = s.rule.finish(at_last_frame=True)
            if last and s.current is not None:
                s.current.end_s = last[1]
            return [(e.start_s, e.end_s) for e in s.episodes]

    def _close(self, s: _Session) -> None:
        last = s.rule.finish(at_last_frame=False)
        if last and s.current is not None:
            s.current.end_s = last[1]

    def process(self, session_id: str, t_s: float, detections: List[dict], policy: Policy,
                frame_info: Optional[dict] = None) -> dict:
        """detections: raw detector output, dicts with class_name, confidence, box."""
        fire = [d for d in detections if str(d.get("class_name", "")).lower() == "fire"]
        started = False
        with self._lock:
            s = self._sessions.get(session_id)
            if s is not None and s.policy.key != policy.key:
                self._close(s)
                s = None
            if s is not None and s.rule.last_t is not None:
                dt = t_s - s.rule.last_t
                if dt < -SEEK_BACK_S or dt > SEEK_FORWARD_S:
                    self._close(s)
                    s = None
                elif dt <= 0:
                    return self._state(s, False, skipped=True)
            if s is None:
                s = self._sessions[session_id] = _Session(policy)
            ev = s.rule.step(t_s, [float(d["confidence"]) for d in fire])
            if ev and ev[0] == "start":
                self._n += 1
                eid = f"ep-{int(time.time() * 1000)}-{self._n}"
                s.episodes.append(Episode(eid, f"{session_id}_{eid}", ev[1]))
                del s.episodes[:-MAX_EPISODES_KEPT]
                started = True
            cur = s.current
            if ev and ev[0] == "end" and cur is not None:
                cur.end_s = ev[1][1]
            elif cur is not None:
                seen = [d for d in fire if float(d["confidence"]) >= policy.low]
                if seen:
                    best = max(seen, key=lambda d: float(d["confidence"]))
                    if float(best["confidence"]) >= cur.max_confidence:
                        cur.max_confidence, cur.box = float(best["confidence"]), list(best["box"])
            state = self._state(s, started)
            new_ep = cur if started else None
        if new_ep is not None and self.on_start is not None:
            self.on_start(session_id, new_ep, frame_info or {})
        return state

    @staticmethod
    def _state(s: _Session, started: bool, skipped: bool = False) -> dict:
        cur = s.current
        return dict(active=cur is not None, started=started, skipped_frame=skipped,
                    episode_id=cur.episode_id if cur else None, policy=s.policy.as_dict(),
                    episodes=[e.as_dict() for e in s.episodes])
