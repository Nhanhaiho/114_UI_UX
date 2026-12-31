"""Per-frame split used by /api/infer/image: one raw detection list goes to two independent consumers.

  raw detections (every box >= the inference floor)
     |-- alarm:   AlarmManager (thesis rule R at the model's policy)  -> alarm state, e-mail on episode start
     |-- display: DisplayManager (GraceTracker at the slider value)    -> boxes drawn on screen

The display output is never fed to the alarm, and the slider never reaches the alarm.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from app.alarm_rule import AlarmManager, Policy
from app.display_tracker import DisplayManager, KEEP_RATIO

LIVE_SOURCES = ("video", "camera")


def inference_floor(slider: float, policies: List[Policy]) -> float:
    """Lowest confidence any consumer needs: the display keep level and every candidate policy's low."""
    return min([slider * KEEP_RATIO] + [p.low for p in policies])


class LivePipeline:
    def __init__(self, alarm: AlarmManager, display: DisplayManager, two_tier=None):
        self.alarm, self.display, self.two_tier = alarm, display, two_tier

    def reset_session(self, session_id: str) -> None:
        self.alarm.reset_session(session_id)
        if self.two_tier is not None:
            self.two_tier.reset_session(session_id)
        self.display.reset_session(session_id)

    def reset_all(self) -> None:
        self.alarm.reset_all()
        if self.two_tier is not None:
            self.two_tier.reset_all()
        self.display.reset_all()

    def frame(self, session_id: Optional[str], source_type: str, t_s: Optional[float], raw: List[dict],
              slider: float, policy: Policy, gen_id: Optional[int] = None,
              frame_info: Optional[dict] = None, steps: Optional[List[dict]] = None) -> Tuple[List[dict], Optional[dict]]:
        """Returns (boxes to draw, alarm state or None). Images and frames without a session or time: no alarm,
        boxes >= slider drawn as they are. steps: frames for the two-tier alarm (LFG-v1 on server-decoded video),
        which then replaces rule R."""
        if source_type not in LIVE_SOURCES or not session_id or t_s is None:
            return [dict(d, confidence=round(d["confidence"], 4)) for d in raw if d["confidence"] >= slider], None
        if steps is not None:
            alarm = self.two_tier.process(session_id, steps, policy, frame_info)
        else:
            alarm = self.alarm.process(session_id, t_s, raw, policy, frame_info)
        shown = self.display.update(session_id, raw, t_s, gen_id, slider)
        return shown, alarm
