"""Per-portrait calibration of the mouth's rest opening and range of movement.

The behaviour model predicts lip motion as offsets in LivePortrait's keypoint space, relative
to a rest mouth. The same offset looks different on different faces: on some photos /p b m/
just closes the lips and vowels open them; on others (closed lips, a child's face, a painting)
closing overshoots and the lips stay pressed through the vowels as well (portrait evaluation,
2 Dec 2026: 58-100 % of vowels pressed shut on such faces).

At registration the portrait's own response is measured and two numbers are set:

1. the rendered rest mouth is brought to ratio 0.15 (closed loop, ``Runtime._calibrate_rest``);
2. the model's mean articulation offsets (measured on the validation speakers: open vowels,
   and /p b m/ at half strength so that the measurement stays above "fully closed") are rendered
   on the portrait and their lip-opening ratios measured with the renderer's own 203-point
   landmarks; this gives the face's opening and closing slopes;
3. the rest opening R and the articulation gain g are solved from
   R + g * closing = TARGET_BILABIAL and R + g * opening = TARGET_VOWEL, the rest mouth is
   recalibrated to R, and the result is verified with one more render.

Targets come from the portraits that animate correctly (``probe_portraits`` in
``modal/apps/portrait_eval.py``: /p b m/ lands at 0.013-0.050 on those faces, 0.001-0.006 on the
pressed ones). Well under a second, once per portrait.
"""
from __future__ import annotations

import numpy as np

TARGET_BILABIAL = 0.03
TARGET_VOWEL = 0.22
# Rest mouth in pauses (lips relaxed, nearly touching), cross-faded in by the behaviour layer.
SILENT_REST = 0.06
GAIN_RANGE = (0.5, 1.6)
# The speaking rest must stay moderately open: a relaxed mouth held open with the teeth showing
# reads as a smile (MEAD evaluation, 2 Dec 2026: rest up to 0.31 turned neutral speech into
# "happy", emotion F1 0.777 -> 0.669). Above the cap, the gain is lowered instead, so /p b m/
# still just closes (softer closures) rather than pressing. Cap sweep (12 portraits / 80 MEAD
# clips): 0.12 -> 26 % pressed vowels, F1 0.720; 0.15 -> 16 %, 0.720; 0.18 -> 7 %, 0.708;
# 0.21 -> 6 %, 0.708; none -> 5 %, 0.669.
REST_RANGE = (0.08, 0.21)


def calibrate_mouth(rt, avatar, x_s_kp: np.ndarray, probes: dict, target_bilabial: float | None = None,
                    target_vowel: float | None = None) -> dict:
    """Sets ``avatar.lip_delta`` (rest opening) and ``avatar.articulation_gain``. ``probes``:
    {"open": (69,), "bilabial": (69,)} mean articulation offsets (lip keypoints only)."""
    from .behaviour_emostream import absolute_motion

    tb = TARGET_BILABIAL if target_bilabial is None else target_bilabial
    tv = TARGET_VOWEL if target_vowel is None else target_vowel
    deg = rt.source_degrees(avatar)

    def ratio(delta: np.ndarray) -> float | None:
        return rt.rendered_lip_ratio(avatar, absolute_motion(avatar.x_s_info, deg, delta))

    rt._calibrate_rest(avatar, x_s_kp, 0.15)
    r0 = avatar.rest_ratio
    log: dict = {"rest_before": avatar.rest_ratio_before, "rest": r0}
    avatar.articulation_gain = 1.0
    if r0 is None:
        log["failed"] = "no face in the rendered rest frame"
        avatar.mouth_calibration = log
        return log
    rv = ratio(probes["open"])
    scale = 0.5
    rb = ratio(scale * probes["bilabial"])
    if rb is not None and rb < 0.01:                 # still at "fully closed": measure smaller
        scale = 0.25
        rb = ratio(scale * probes["bilabial"])
    if rv is None or rb is None:
        log["failed"] = "landmarks"
        avatar.mouth_calibration = log
        return log
    s_open = rv - r0                                  # ratio change per unit gain, opening
    s_close = (rb - r0) / scale                       # ratio change per unit gain, closing (< 0)
    log.update(open=round(rv, 3), bilabial_scaled=round(rb, 3), scale=scale,
               slope_open=round(s_open, 3), slope_close=round(s_close, 3))
    if s_open - s_close > 0.02:
        g = float(np.clip((tv - tb) / (s_open - s_close), *GAIN_RANGE))
        rest = tb - g * s_close
        if rest > REST_RANGE[1]:            # priority: a neutral-looking rest, then no pressing
            rest = REST_RANGE[1]
            g = float(np.clip((rest - tb) / -s_close, *GAIN_RANGE)) if s_close < 0 else g
        rest = float(np.clip(rest, *REST_RANGE))
        rt._calibrate_rest(avatar, x_s_kp, rest)
        avatar.articulation_gain = g
        log.update(gain=round(g, 3), rest_target=round(rest, 3), rest_final=avatar.rest_ratio)
        vb, vv = ratio(g * probes["bilabial"]), ratio(g * probes["open"])
        log.update(check_bilabial=None if vb is None else round(vb, 3), check_vowel=None if vv is None else round(vv, 3))
    _silent_rest(rt, avatar, x_s_kp, log)
    avatar.mouth_calibration = log
    return log


def _silent_rest(rt, avatar, x_s_kp, log: dict) -> None:
    """A second lip offset for pauses: the speaking rest is kept slightly open so that vowels
    open, but people at rest relax their mouths nearly closed. ``avatar.lip_delta_silent``."""
    speak_delta, speak_rest = avatar.lip_delta, avatar.rest_ratio
    rt._calibrate_rest(avatar, x_s_kp, SILENT_REST)
    if avatar.lip_delta is not None:
        avatar.lip_delta_silent = avatar.lip_delta
    elif speak_delta is not None:       # the photo itself is already at the silent rest
        avatar.lip_delta_silent = np.zeros_like(speak_delta)
    log["silent_rest"] = avatar.rest_ratio
    avatar.lip_delta, avatar.rest_ratio = speak_delta, speak_rest
