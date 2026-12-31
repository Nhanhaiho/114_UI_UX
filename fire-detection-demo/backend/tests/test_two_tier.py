"""LFG-v1's alarm in the demo (app/two_tier.py, app/learned_gate.py) against the thesis code, and the catalog."""
import random
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
THESIS = BACKEND.parents[2] / "114"
needs_thesis = pytest.mark.skipif(not (THESIS / "src/fire_warning/vms_demo.py").is_file(), reason="thesis repo not available")

from app import two_tier as tt  # noqa: E402
from app.model_catalog import CATALOG  # noqa: E402


def stream(seed, n=400, dt=0.1):
    """Random fire boxes that come, go, jump and change score."""
    r, x, y, on, out = random.Random(seed), 200.0, 150.0, False, []
    for i in range(n):
        if r.random() < 0.05:
            on = not on
        if r.random() < 0.04:
            x, y = r.uniform(50, 500), r.uniform(50, 300)
        out.append((i * dt, [[x, y, x + 40, y + 50, r.uniform(0.2, 0.95), 0]] if on else []))
    return out


@needs_thesis
def test_alarm_logic_equals_thesis():
    sys.path.insert(0, str(THESIS / "src"))
    from fire_warning import vms_demo as v
    assert tt.SUSPECT == v.POLICY[True]
    assert tt.DANGER == dict(v.POLICY[True], confirm=v.DANGER_CONFIRM["flicker1"], high=v.DANGER["high"],
                             location_ratio=v.DANGER_LOCATION)
    starts = 0
    for seed in range(60):
        for p in (tt.SUSPECT, tt.DANGER):
            a, b = tt.AlarmLogic(**p), v.AlarmLogic(**p)
            for t, d in stream(seed):
                ra, rb = a.step(t, d), b.step(t, d)
                assert ra == rb
                starts += ra[0] == "start"
    assert starts > 50
    for k in ("CLASSES", "CONF", "LOW", "STEP"):
        assert getattr(tt.ScreenFilter, k) == getattr(v.ScreenFilter, k)


@needs_thesis
def test_learned_gate_is_the_thesis_file():
    norm = lambda p: p.read_text(encoding="utf-8")
    assert norm(BACKEND / "app/learned_gate.py") == norm(THESIS / "src/fire_warning/learned_gate.py")


def step(t, conf, kept=True, x=100):
    box = [[x, 100, x + 60, 180, conf, 0]]
    return dict(t=t, w=640, h=360, raw=box, kept=box if kept else [])


def run(mgr, steps):
    pol = tt.danger_policy("lfg_v1_s42")
    return [mgr.process("s", steps[i:i + 3], pol) for i in range(0, len(steps), 3)]


def test_steady_fire_goes_amber_then_red_and_emails_once():
    calls = []
    states = run(tt.TwoTierManager(on_start=lambda *a: calls.append(a)), [step(i / 10, 0.8) for i in range(30)])
    amber = next(i for i, s in enumerate(states) if s["suspect"]["active"])
    red = next(i for i, s in enumerate(states) if s["active"])
    assert amber < red and len(calls) == 1 and len(states[-1]["episodes"]) == 1


def test_no_red_alarm_for_screen_fire_weak_fire_or_moving_boxes():
    for steps in ([step(i / 10, 0.9, kept=False) for i in range(40)], [step(i / 10, 0.55) for i in range(40)],
                  [step(i / 10, 0.9, x=100 if (i // 3) % 2 else 450) for i in range(40)]):
        states = run(tt.TwoTierManager(), steps)
        assert states[-1]["suspect"]["active"] and not any(s["active"] for s in states)


def test_seek_back_closes_the_episode():
    mgr = tt.TwoTierManager()
    run(mgr, [step(i / 10, 0.8) for i in range(30)])
    s = run(mgr, [step(0.0, 0.8)])[-1]
    assert not s["active"] and s["episodes"][0]["end_ms"] is not None


def test_catalog_has_the_12_designs_and_the_baseline():
    final = [e for e in CATALOG if e["group"] == "final"]
    designs = {e["design"] for e in final}
    assert len(designs) == 13 and len(final) == 26 and "YOLO26n-P2-FT" in designs
    assert all({e["seed"] for e in final if e["design"] == d} == {"42", "2026"} for d in designs)
    assert len({e["key"] for e in CATALOG}) == len(CATALOG)
