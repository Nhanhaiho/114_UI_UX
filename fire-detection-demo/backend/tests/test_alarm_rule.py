"""Backend alarm (app/alarm_rule.py) against the thesis rule R.

Data: the thesis repo's research/ui-tracker-test-20261128 (cached detections of development videos 6, 7, 13, 14, 21,
23 and fire-free 15, 2; results.json). Skipped when the thesis repo is not on this machine. Set THESIS_REPO to
point elsewhere. No video is opened.

1. Episodes from AlarmManager equal replay.py episodes() (extracted with ast) frame for frame, native and 4 FPS.
2. Alarmed videos, first-alarm delays, median delay, false episodes and seconds equal the R@pol rows of results.json
   for every arm and both rates.
3. The GraceTracker display never changes the alarm: same alarm states for every slider value.
"""
import ast
import gzip
import hashlib
import json
import os
import statistics
from pathlib import Path

import pytest

from app.alarm_rule import POLICIES, AlarmManager, resolve_policy, run_episodes
from app.display_tracker import DisplayManager
from app.live_pipeline import LivePipeline

REPO = Path(os.environ.get("THESIS_REPO", "D:/Python/Projects/114"))
RES = REPO / "research"
TEST = RES / "ui-tracker-test-20261128"
REPLAY = RES / "home-videos-split-20261117/video-stage/replay.py"
REFS = [RES / "ultra-early-baseline-20261112/early-references-v2-uniform-1349156e660ae1ac2d5d368016cce2fbb81e0cd40f8b00a219dccdd9cb200418.json",
        RES / "home-videos-split-20261117/video-stage/rooftop_onset_labels_v1.json"]
FIRE, NOFIRE = ["6", "7", "13", "14", "21", "23"], ["15", "2"]
ARMS = ["plain_s42", "plain_s2026", "coatt_s42", "coatt_s2026"]

pytestmark = pytest.mark.skipif(not (TEST / "results.json").is_file(), reason="thesis repo not available")


def _replay_episodes():
    src = REPLAY.read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "episodes")
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(REPLAY), "exec"), ns)
    return ns["episodes"]


def _refs():
    refs = {}
    for p in REFS:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if "frames" in doc:
            for f in doc["frames"]:
                refs.setdefault(f["video"], dict(onset=f["onset_pts_s"], neutral=None))
        else:
            for v in doc["videos"]:
                if v["onset_frame_index"] is not None:
                    refs[v["video"]] = dict(onset=v["onset_pts_s"], neutral=v.get("neutral_start_s"))
    return refs


def _cache(arm, v):
    with gzip.open(TEST / "caches" / f"{arm}__{v}.json.gz", "rt", encoding="utf-8") as fh:
        c = json.load(fh)
    W, H = c["width"], c["height"]
    dets = {i: d for i, d in c["detections"]}
    frames = [[dict(class_id=int(b[5]), class_name="fire" if b[5] == 0 else "smoke", confidence=b[4],
                    box=[b[0] / W, b[1] / H, b[2] / W, b[3] / H]) for b in dets.get(i, [])] for i in range(len(c["pts_s"]))]
    return c["pts_s"], frames


def _sample(pts, rate):
    if rate == "native":
        return list(range(len(pts)))
    out, last = [], None
    for i, t in enumerate(pts):
        if last is None or t >= last + 0.25 - 1e-9:
            out.append(i)
            last = t
    return out


def _backend_episodes(arm, pts, frames, idx):
    mgr = AlarmManager()
    pol = resolve_policy(arm, gate_applied=False)
    for i in idx:
        mgr.process("s", pts[i], frames[i], pol)  # raw boxes (cache floor 0.05), smoke included
    return mgr.end_of_stream("s")


@pytest.fixture(scope="module")
def data():
    results = json.loads((TEST / "results.json").read_text(encoding="utf-8"))
    return dict(results=results, refs=_refs(), replay=_replay_episodes(),
                caches={(a, v): _cache(a, v) for a in ARMS for v in FIRE + NOFIRE})


def test_policy_file_matches_thesis_sources():
    for rel, sha in POLICIES["sources"].items():
        assert hashlib.sha256((REPO / rel).read_bytes()).hexdigest() == sha, rel
    assert hashlib.sha256(REPLAY.read_bytes()).hexdigest() == POLICIES["rule_source"]["sha256"]
    mivia = json.loads((RES / "mivia-test-20261127/policies.json").read_text())["policies"]
    for arm in ARMS:
        p = resolve_policy(arm, False)
        assert p.documented and (p.high, p.low, p.confirm, p.grace) == (mivia[arm]["high"], mivia[arm]["low"], mivia[arm]["confirm"], 1.5)
    for arm in ("coatt_s42", "coatt_s2026"):
        p = resolve_policy(arm, True)
        assert (p.high, p.low, p.confirm) == (mivia[arm + "gate"]["high"], mivia[arm + "gate"]["low"], mivia[arm + "gate"]["confirm"])
    cmp = json.loads((RES / "flicker-check-20261126/replay/replay_compare.json").read_text())
    for s in ("s42", "s2026"):
        p, c = resolve_policy(f"plain_{s}", True), cmp[s + "gate"]["chosen"]
        assert (p.high, p.low, p.confirm) == (c["high"], c["low"], c["confirm"])
    fb = resolve_policy("yolo11m_s42", False)
    assert not fb.documented and (fb.high, fb.low, fb.confirm, fb.grace) == (0.3, 0.2, 0.5, 1.5)
    assert not resolve_policy("plain_s42", False, checkpoint_sha="0" * 64).documented


@pytest.mark.parametrize("rate", ["native", "4fps"])
@pytest.mark.parametrize("arm", ARMS)
def test_episodes_equal_replay(data, arm, rate):
    pol = POLICIES["arms"][arm]["gate_off"]
    p = dict(high=pol["high"], low=pol["low"], confirm=pol["confirm"], grace=POLICIES["grace"])
    for v in FIRE + NOFIRE:
        pts, frames = data["caches"][(arm, v)]
        idx = _sample(pts, rate)
        sub = dict(pts_s=[pts[i] for i in idx],
                   detections=[[k, [d["box"] + [d["confidence"], 0 if d["class_name"] == "fire" else 1]
                                    for d in frames[i] if d["confidence"] >= p["low"]]] for k, i in enumerate(idx)])
        want, _ = data["replay"](sub, p)
        assert _backend_episodes(arm, pts, frames, idx) == want, (arm, rate, v)
        assert run_episodes(sub["pts_s"], [[d["confidence"] for d in frames[i] if d["class_name"] == "fire"] for i in idx],
                            **p) == want


@pytest.mark.parametrize("rate", ["native", "4fps"])
@pytest.mark.parametrize("arm", ARMS)
def test_measures_equal_results_json(data, arm, rate):
    row = next(r for r in data["results"]["rows"]
               if r["model"] == arm and r["rate"] == rate and r["tracker"] == "R@pol" and not r["nms"])
    delays, false_eps, false_sec = [], 0, 0.0
    for v in FIRE + NOFIRE:
        pts, frames = data["caches"][(arm, v)]
        eps = _backend_episodes(arm, pts, frames, _sample(pts, rate))
        if v in NOFIRE:
            false_eps += len(eps)
            false_sec += sum(e - s for s, e in eps)
            assert row["per_video"][v]["false_episodes"] == len(eps)
            continue
        r = data["refs"][f"{v}.mp4"]
        cut = r["neutral"] if r["neutral"] is not None else r["onset"]
        fe = [e for e in eps if e[0] < cut - 1e-6]
        false_eps += len(fe)
        false_sec += sum(min(e[1], cut) - e[0] for e in fe)
        post = [e for e in eps if e[1] >= r["onset"]]
        delay = max(0.0, post[0][0] - r["onset"]) if post else None
        if delay is not None:
            delays.append(delay)
        assert row["per_video"][v]["first_alarm_delay_s"] == (None if delay is None else round(delay, 3)), (v,)
        assert row["per_video"][v]["false_episodes_pre_onset"] == len(fe)
    assert row["alarmed_fire_videos"] == len(delays)
    assert row["median_delay_s"] == (round(statistics.median(delays), 2) if delays else None)
    assert row["false_episodes"] == false_eps
    assert row["false_seconds"] == round(false_sec, 2)


@pytest.mark.parametrize("arm", ["plain_s42", "coatt_s42"])
def test_display_never_changes_alarm(data, arm):
    pol = resolve_policy(arm, False)
    runs = {}
    for slider in (0.05, 0.25, 0.60, 0.95):
        pipe = LivePipeline(AlarmManager(), DisplayManager())
        states, shown_n = [], 0
        for v in ("14", "13", "2"):
            pts, frames = data["caches"][(arm, v)]
            for i in _sample(pts, "4fps"):
                shown, alarm = pipe.frame(f"s{v}", "video", pts[i], frames[i], slider, pol, gen_id=1)
                states.append((v, pts[i], alarm["active"], alarm["started"], alarm["episode_id"] is not None,
                               [(e["start_ms"], e["end_ms"]) for e in alarm["episodes"]]))
                shown_n += len(shown)
        runs[slider] = (states, shown_n)
    ref = runs[0.25][0]
    assert all(s == ref for s, _ in runs.values())
    assert len({n for _, n in runs.values()}) > 1  # the slider does change what is drawn
    assert any(st[2] for st in ref)  # and an alarm did happen


def test_on_start_called_once_per_episode(data):
    calls = []
    mgr = AlarmManager(on_start=lambda sid, ep, info: calls.append((sid, ep.event_id, ep.start_s, info.get("k"))))
    pol = resolve_policy("coatt_s42", False)
    pts, frames = data["caches"][("coatt_s42", "13")]
    for i in _sample(pts, "native"):
        mgr.process("s15", pts[i], frames[i], pol, {"k": 1})
    eps = mgr.end_of_stream("s15")
    assert len(eps) > 0 and [c[2] for c in calls] == [s for s, _ in eps]
    assert len({c[1] for c in calls}) == len(calls) and all(c[1].startswith("s15_ep-") for c in calls)
