"""Scores renders of one recording on many portraits (``modal/apps/portrait_eval.py``).

Per portrait, from 106 landmarks per frame and the recording's phoneme alignment:

* mouth: inner-lip gap (normalised by eye distance) at the centre of each sound class, its mean
  absolute error against real speakers (MEAD validation reference, measured with the same
  landmarks: ``docs/iterations/current_iteration/bilabial_closure_experiments.md``), the contrast
  open vowel minus /p b m/ (real 0.131), the share of speech frames with the lips pressed shut
  (gap < 0.03; real speakers close only around /p b m/), and the gap in pauses;
* motion: head translation and roll variation, how much of it is in speech rhythm, and blinks.

    python -m evaluation.benchmarks.portrait_eval outputs/portrait_eval pe_base [pe_other ...]
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np

from evaluation.benchmarks.viseme_eval import VISEMES, viseme_of

UP, LO = [62, 66, 70], [60, 54, 57]
REAL_GAP = {"bilabial (p b m)": 0.102, "labiodental (f v)": 0.125, "dental (th)": 0.189,
            "rounded (oo w oh)": 0.182, "open (ah aa)": 0.233, "spread (ee)": 0.191,
            "postalveolar (sh ch j)": 0.166}
REAL_CONTRAST = REAL_GAP["open (ah aa)"] - REAL_GAP["bilabial (p b m)"]


def score(lm_json: dict, alignment: dict) -> dict:
    t = np.asarray(lm_json["times"])
    L = np.asarray(lm_json["landmarks"], dtype=np.float32)
    ok = ~np.isnan(L).any(axis=(1, 2))
    if ok.mean() < 0.5:
        return {"error": "face not tracked", "tracked": float(ok.mean())}
    le, re = L[:, 33:43].mean(1), L[:, 87:97].mean(1)
    eyes = np.linalg.norm(le - re, axis=1)
    gap = (L[:, LO, 1].mean(1) - L[:, UP, 1].mean(1)) / eyes
    phones = [p for s in alignment["segments"] for p in s["phones"]]
    speech = np.zeros(len(t), bool)
    for p in phones:
        speech |= (t >= p["start"]) & (t <= p["end"])
    pause = ~speech & ok
    by: dict[str, list[float]] = {v: [] for v in VISEMES}
    closed = []
    for p in phones:
        v = viseme_of(p["p"])
        if v is None:
            continue
        c = (p["start"] + p["end"]) / 2
        win = (t >= c - 0.04) & (t <= c + 0.04) & ok
        if win.any():
            by[v].append(float(np.nanmean(gap[win])))
        if v.startswith("bilabial"):
            w2 = (t >= p["start"] - 0.1) & (t <= p["end"] + 0.02) & ok
            closed.append(bool(w2.any() and np.nanmin(gap[w2]) < 0.03))
    classes = {v: round(float(np.mean(x)), 3) for v, x in by.items() if x}
    err = float(np.mean([abs(classes[v] - REAL_GAP[v]) for v in classes]))
    vowels = [p for p in phones if viseme_of(p["p"]) in ("open (ah aa)", "spread (ee)", "rounded (oo w oh)")]
    vowel_win = np.zeros(len(t), bool)
    for p in vowels:
        vowel_win |= (t >= p["start"]) & (t <= p["end"])
    vowel_win &= ok
    # head motion: face centre (all landmarks) and roll from the eye line, in eye distances / degrees
    centre = L[:, :, :].mean(1) / eyes.mean()
    roll = np.degrees(np.arctan2(re[:, 1] - le[:, 1], re[:, 0] - le[:, 0]))
    c_ok, r_ok = centre[ok], roll[ok]
    dc = np.linalg.norm(np.diff(c_ok, axis=0), axis=1) * 25        # eye distances per second
    # blinks: eye-region height / width dips below 60 % of the median
    def eye_open(a, b):
        pts = L[:, a:b]
        return (pts[:, :, 1].max(1) - pts[:, :, 1].min(1)) / (pts[:, :, 0].max(1) - pts[:, :, 0].min(1) + 1e-6)
    eo = (eye_open(33, 43) + eye_open(87, 97)) / 2
    med = np.nanmedian(eo[ok])
    shut = (eo < 0.6 * med) & ok
    blinks = int(np.sum(shut[1:] & ~shut[:-1]))
    secs = float(t[ok][-1] - t[ok][0])
    return {
        "tracked": round(float(ok.mean()), 3),
        "gap_by_class": classes,
        "gap_error_vs_real": round(err, 3),
        "open_minus_bilabial": round(classes.get("open (ah aa)", np.nan) - classes.get("bilabial (p b m)", np.nan), 3),
        "pressed_during_vowels": round(float((gap[vowel_win] < 0.03).mean()), 3) if vowel_win.any() else None,
        "pressed_during_speech": round(float((gap[speech & ok] < 0.03).mean()), 3),
        "bilabial_full_closure": round(float(np.mean(closed)), 2) if closed else None,
        "gap_outside_phonemes": round(float(np.nanmedian(gap[pause])), 3) if pause.any() else None,
        "speech_gap_p90": round(float(np.nanpercentile(gap[speech & ok], 90)), 3),
        "head_centre_std": round(float(np.linalg.norm(c_ok.std(0))), 4),
        "head_speed_mean": round(float(dc.mean()), 4),
        "roll_std_deg": round(float(r_ok.std()), 2),
        "blinks_per_min": round(blinks / max(secs, 1e-6) * 60, 1),
    }


def main(root: str, tags: list[str]) -> dict:
    out = {}
    for tag in tags:
        d = os.path.join(root, tag)
        audio = json.load(open(os.path.join(d, "render.json"), encoding="utf-8")).get("audio", "")
        name = os.path.splitext(os.path.basename(audio))[0] if audio else ""
        apath = os.path.join(root, f"alignment_{name}.json")
        alignment = json.load(open(apath if name and os.path.exists(apath) else os.path.join(root, "alignment.json"),
                                   encoding="utf-8"))
        rows = {}
        for f in sorted(os.listdir(d)):
            if f.endswith(".json") and f not in ("render.json", "score.json"):
                rows[f[:-5]] = score(json.load(open(os.path.join(d, f), encoding="utf-8")), alignment)
        good = [r for r in rows.values() if "error" not in r]
        keys = ["gap_error_vs_real", "open_minus_bilabial", "pressed_during_vowels", "pressed_during_speech",
                "head_centre_std", "roll_std_deg", "blinks_per_min"]
        mean = {k: round(float(np.nanmean([r[k] for r in good if r.get(k) is not None])), 3) for k in keys}
        worst = max(good, key=lambda r: r["gap_error_vs_real"])["gap_error_vs_real"] if good else None
        out[tag] = {"portraits": rows, "mean": mean, "worst_gap_error": worst}
        with open(os.path.join(d, "score.json"), "w", encoding="utf-8") as fh:
            json.dump(out[tag], fh, indent=1, ensure_ascii=False)
    return out


if __name__ == "__main__":
    res = main(sys.argv[1], sys.argv[2:])
    for tag, r in res.items():
        print(f"== {tag}  mean {r['mean']}  worst gap error {r['worst_gap_error']}")
        for name, s in r["portraits"].items():
            if "error" in s:
                print(f"  {name:20s} {s}")
                continue
            print(f"  {name:20s} err {s['gap_error_vs_real']:.3f}  open-bil {s['open_minus_bilabial']:+.3f}  "
                  f"pressed vowel {s['pressed_during_vowels']}  speech {s['pressed_during_speech']}  "
                  f"off-phoneme gap {s['gap_outside_phonemes']}  head std {s['head_centre_std']:.4f} roll {s['roll_std_deg']:.2f}  "
                  f"blinks/min {s['blinks_per_min']}")
