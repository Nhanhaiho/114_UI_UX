"""Demo model catalog. group "final" = the report's 12 candidate designs and their baseline (seeds 42 and 2026);
the other groups are earlier checkpoints and external detectors.

The 12 designs (Report.docx, Table VI.1): ten re-trained detectors (the checkpoints scored on home validation in the
thesis repo's research/baseline-wins-20261221) and two flicker gates on the baseline's own weights, HTFG (hand-tuned)
and LFG-v1 (learned). The ten have no alarm policy chosen on development videos, so they use the fallback policy.
LFG-v1 uses the final system's two-tier alarm (app/two_tier.py) on video files.

The alarm uses app/alarm_policies.json (rule R, checked against the thesis files by tests/test_alarm_rule.py); the
alarm_* fields below are kept for reference only and are not read by the alarm.

Policies (start / continue confidence, confirm time) come from the thesis repo:
  - plain (deployed video-stage model, mixed + mined negatives): research/flicker-check-20261126/FROZEN_TEST.md
  - SRC co-attention, self-attention, YOLOv8s fine-tuned: research/flicker-check-20261126/generality/FROZEN_GENERALITY.md
    (each arm's development-chosen policy, gate on and off chosen separately)
  - YOLO11m fine-tuned and the raw external models: the fair study's fixed policy 0.30 / 0.20 / 0.5 s
    (research/fair-study-20261122/eval/recipes_test/MASTER_TABLE.md); the gate was not test-run on them.

`gate` entries use the training-free flicker gate (a = 1, T = T90) and work only on video files found in
FLICKER_VIDEO_DIR; on other inputs they run as the same model without the gate.
"""
from pathlib import Path

TR = Path.home() / "Downloads/Fire/training"
FT = TR / "fair_study_20261122/ft_outputs"
EXT = TR / "external_models_20261121"
THESIS = Path(__file__).resolve().parents[4] / "114"  # the thesis repo, next to this one (optional)
WEIGHTS = Path(__file__).resolve().parents[1] / "weights"
FINAL = WEIGHTS / "final"      # in the repo: LFG-v1, HTFG and the baseline
DESIGNS = WEIGHTS / "designs"  # the ten retrained designs, installed by get_designs.py
BW = Path.home() / "Downloads/Fire/bw_weights_20261221/bwweights"
BW_CODE = THESIS / "research/baseline-wins-20261221/pretrain/code"


def _e(key, label, path, policy, gate=False, code=None, group="", design=None, seed=None, note="", lfg=None):
    hi, lo, ms = policy
    return dict(key=key, label=label, path=str(path), code_dir=str(code) if code else None, gate=gate,
                alarm_high=hi, alarm_low=lo, alarm_confirm_ms=ms, group=group,
                design=design, seed=seed, note=note, lfg=str(lfg) if lfg else None)


CATALOG = []
for s in ("42", "2026"):
    CATALOG += [
        _e(f"plain_s{s}", f"YOLO26n-P2-FT s{s}", FINAL / f"mneg_{s}_last.pt", (0.30, 0.20, 500), group="final",
           design="YOLO26n-P2-FT", seed=s, note="baseline"),
        _e(f"lfg_v1_s{s}", f"LFG-v1 s{s}", FINAL / f"mneg_{s}_last.pt", (0.60, 0.30, 1000), True, group="final",
           design="LFG-v1", seed=s, note="final system", lfg=FINAL / f"flicker1_{s}.pt"),
        _e(f"plain_s{s}_gate", f"HTFG s{s}", FINAL / f"mneg_{s}_last.pt", (0.40, 0.30, 500), True, group="final",
           design="HTFG", seed=s, note="hand-tuned flicker gate"),
    ]
for arm, name in (("dense", "Dense Fusion"), ("swt", "SWT"), ("coatt", "Co-Attention SRC"), ("dwt1", "DWT-1"), ("dwt2", "DWT-2"),
                  ("crosscue", "Cross-Cue"), ("adaptive", "Adaptive Gate"), ("selfatt", "Self-Attention"),
                  ("detailgate", "Detailgate"), ("dysample", "DySample")):
    for s in ("42", "2026"):
        local = DESIGNS / f"{arm}_s{s}.pt"
        path, code = (local, DESIGNS / "code") if local.is_file() else (BW / f"{arm}_s{s}/last.pt", BW_CODE)
        CATALOG.append(_e(f"final_{arm}_s{s}", f"{name} s{s}", path, (0.30, 0.20, 500), code=code, group="final", design=name, seed=s))
_COATT = {"42": ((0.35, 0.25, 1000), (0.35, 0.25, 1000)), "2026": ((0.40, 0.30, 1000), (0.25, 0.15, 1000))}
_SELF = {"42": ((0.35, 0.25, 500), (0.40, 0.30, 500)), "2026": ((0.30, 0.20, 500), (0.25, 0.15, 500))}
_V8S = {"42": ((0.40, 0.30, 0), (0.30, 0.20, 1000)), "2026": ((0.30, 0.20, 500), (0.35, 0.25, 1000))}
for s in ("42", "2026"):
    d = FT / f"fair_ft_coatt_s{s}_new"
    CATALOG += [
        _e(f"coatt_s{s}", f"SRC co-attention (fair study) s{s}", d / "train/weights/last.pt", _COATT[s][0], code=d / "model_code", group="thesis"),
        _e(f"coatt_s{s}_gate", f"SRC co-attention + flicker gate s{s}", d / "train/weights/last.pt", _COATT[s][1], True, code=d / "model_code", group="thesis"),
    ]
for s in ("42", "2026"):
    d = FT / f"fair_ft_selfatt_s{s}_new"
    CATALOG += [
        _e(f"selfatt_s{s}", f"Self-attention P2 (fair study) s{s}", d / "train/weights/last.pt", _SELF[s][0], code=d / "model_code", group="thesis"),
        _e(f"selfatt_s{s}_gate", f"Self-attention P2 + flicker gate s{s}", d / "train/weights/last.pt", _SELF[s][1], True, code=d / "model_code", group="thesis"),
    ]
for s in ("42", "2026"):
    d = FT / f"ext_ft_yolov8s_s{s}"
    CATALOG += [
        _e(f"yolov8s_ft_s{s}", f"YOLOv8s fine-tuned s{s}", d / "train/weights/last.pt", _V8S[s][0], group="external"),
        _e(f"yolov8s_ft_s{s}_gate", f"YOLOv8s fine-tuned + flicker gate s{s}", d / "train/weights/last.pt", _V8S[s][1], True, group="external"),
    ]
for s in ("42", "2026"):
    CATALOG.append(_e(f"yolo11m_ft_s{s}", f"YOLO11m fine-tuned s{s}", FT / f"ext_ft_yolo11m_s{s}/train/weights/last.pt", (0.30, 0.20, 500), group="external"))
CATALOG += [
    _e("ext_fireviewer_yolo11m", "External YOLO11m (fireviewer, as published)", EXT / "fireviewer_yolo11m/best.pt", (0.30, 0.20, 500), group="external"),
    _e("ext_supakorn_yolov8s", "External YOLOv8s (Supakorn, as published)", EXT / "supakorn_yolov8s/fire_smoke_r3_e6_final.pt", (0.30, 0.20, 500), group="external"),
    _e("ext_weslleyskah_yolo26n", "External YOLO26n (weslleyskah, as published)", EXT / "weslleyskah_yolo26n/best.pt", (0.30, 0.20, 500), group="external"),
]

BY_KEY = {e["key"]: e for e in CATALOG}


def available():
    return [e for e in CATALOG if Path(e["path"]).is_file() and (not e["lfg"] or Path(e["lfg"]).is_file())
            and (e["group"] != "final" or not e["code_dir"] or Path(e["code_dir"]).is_dir())]
