"""Mouth calibration on simulated faces (no GPU): the rendered lip ratio responds linearly to
the rest opening and to the two reference motions, and is floored at 0 (lips pressed)."""
import numpy as np
import pytest

from emostream.engine import mouth_calibration as MC


class FakeFace:
    def __init__(self, slope_open: float, slope_close: float):
        self.so, self.sc = slope_open, slope_close
        self.open = np.zeros(69, np.float32)
        self.open[19 * 3 + 1] = 0.01
        self.bil = np.zeros(69, np.float32)
        self.bil[20 * 3 + 1] = -0.01


class FakeAvatar:
    def __init__(self):
        self.x_s_info = {"kp": np.zeros((1, 21, 3), np.float32), "exp": np.zeros((1, 21, 3), np.float32),
                         "t": np.zeros((1, 3), np.float32), "scale": np.ones((1, 1), np.float32),
                         "pitch": np.zeros(1), "yaw": np.zeros(1), "roll": np.zeros(1)}
        self.lip_ratio = 0.0
        self.lip_delta = None
        self.rest_ratio = None
        self.rest_ratio_before = None


class FakeRuntime:
    """Rest opening is set exactly by ``_calibrate_rest``; motion moves it along two slopes."""

    def __init__(self, face: FakeFace):
        self.face = face
        self.rest = 0.0

    def source_degrees(self, avatar):
        return np.zeros(3, np.float32)

    def _calibrate_rest(self, avatar, x_s_kp, target, strength=1.0):
        avatar.rest_ratio_before = self.rest
        self.rest = target
        avatar.lip_delta = np.full((1, 21, 3), target, np.float32)   # encodes the rest it was set to
        avatar.rest_ratio = target

    def rendered_lip_ratio(self, avatar, motion=None):
        rest = float(avatar.lip_delta.reshape(-1)[0]) if avatar.lip_delta is not None else 0.0
        if motion is None:
            return rest
        d = (motion["exp"].reshape(-1) - avatar.x_s_info["exp"].reshape(-1))
        a_open = float(d @ self.face.open[:63] / (self.face.open[:63] @ self.face.open[:63]))
        a_close = float(d @ self.face.bil[:63] / (self.face.bil[:63] @ self.face.bil[:63]))
        return max(0.0, rest + self.face.so * a_open + self.face.sc * a_close)


@pytest.mark.parametrize("slope_open,slope_close", [(0.02, -0.12), (0.015, -0.22), (0.03, -0.10)])
def test_bilabial_closes_and_vowels_open_on_any_face(slope_open, slope_close):
    face = FakeFace(slope_open, slope_close)
    rt, av = FakeRuntime(face), FakeAvatar()
    log = MC.calibrate_mouth(rt, av, np.zeros(63), {"open": face.open, "bilabial": face.bil})
    g = av.articulation_gain
    assert MC.GAIN_RANGE[0] <= g <= MC.GAIN_RANGE[1]
    assert log["check_bilabial"] == pytest.approx(MC.TARGET_BILABIAL, abs=0.01)
    assert log["rest_target"] <= MC.REST_RANGE[1] + 1e-6           # neutral-looking speaking rest
    # vowels reach their target unless the rest cap or the gain bound took priority
    if log["rest_target"] < MC.REST_RANGE[1] - 1e-6 and MC.GAIN_RANGE[0] < g < MC.GAIN_RANGE[1]:
        assert log["check_vowel"] == pytest.approx(MC.TARGET_VOWEL, abs=0.01)
    assert av.lip_delta_silent is not None and log["silent_rest"] == pytest.approx(MC.SILENT_REST)
    assert float(av.lip_delta.reshape(-1)[0]) == pytest.approx(log["rest_target"], abs=1e-3)   # speaking rest restored


def test_measurement_falls_back_when_half_strength_still_closes_fully():
    face = FakeFace(0.02, -0.40)          # half strength alone presses the lips shut from rest 0.15
    rt, av = FakeRuntime(face), FakeAvatar()
    log = MC.calibrate_mouth(rt, av, np.zeros(63), {"open": face.open, "bilabial": face.bil})
    assert log["scale"] == 0.25
    assert log["slope_close"] == pytest.approx(-0.40, abs=0.01)
