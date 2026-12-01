"""Head-motion and blink statistics of real videos, measured exactly as
``evaluation/benchmarks/portrait_eval.py`` measures renders (106 landmarks per frame).

    python -m evaluation.benchmarks.real_motion_stats outputs/portrait_eval/real_mead
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np


def stats(path: str) -> dict:
    d = json.load(open(path, encoding="utf-8"))
    L = np.asarray(d["landmarks"], np.float32)
    L = L[~np.isnan(L).any(axis=(1, 2))]
    le, re = L[:, 33:43].mean(1), L[:, 87:97].mean(1)
    eyes = np.linalg.norm(le - re, axis=1)
    c = L.mean(1) / eyes.mean()
    roll = np.degrees(np.arctan2(re[:, 1] - le[:, 1], re[:, 0] - le[:, 0]))
    speed = np.linalg.norm(np.diff(c, axis=0), axis=1) * 25

    def eye_open(a, b):
        p = L[:, a:b]
        return (p[:, :, 1].max(1) - p[:, :, 1].min(1)) / (p[:, :, 0].max(1) - p[:, :, 0].min(1) + 1e-6)

    e = (eye_open(33, 43) + eye_open(87, 97)) / 2
    shut = e < 0.6 * np.median(e)
    secs = len(L) / 25
    return {"head_centre_std": float(np.linalg.norm(c.std(0))), "head_speed_mean": float(speed.mean()),
            "roll_std_deg": float(roll.std()), "blinks_per_min": float(np.sum(shut[1:] & ~shut[:-1]) / secs * 60),
            "seconds": secs}


if __name__ == "__main__":
    rows = {os.path.splitext(os.path.basename(f))[0]: stats(f) for f in sorted(glob.glob(os.path.join(sys.argv[1], "*.json")))}
    for k, r in rows.items():
        print(f"{k:16s} head std {r['head_centre_std']:.4f} speed {r['head_speed_mean']:.4f} "
              f"roll {r['roll_std_deg']:.2f} blinks/min {r['blinks_per_min']:.1f} ({r['seconds']:.1f} s)")
    keys = ["head_centre_std", "head_speed_mean", "roll_std_deg", "blinks_per_min"]
    print("MEAN", {k: round(float(np.mean([r[k] for r in rows.values()])), 4) for k in keys})
