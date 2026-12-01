import numpy as np

from emostream.engine.natural_motion import LIMITS, NaturalMotion

SR = 16000


def speech_like(seconds: float, seed: int = 0, pause_every: float = 2.0) -> np.ndarray:
    """Syllable-rate amplitude bursts (~5 Hz) of noise, with a 0.6 s pause every few seconds."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = np.clip(np.sin(2 * np.pi * 4.7 * t + rng.random()), 0, None) ** 2 * (0.3 + 0.7 * rng.random())
    env[(t % pause_every) > pause_every - 0.6] = 0.0
    return (env * rng.standard_normal(n) * 0.2 + rng.standard_normal(n) * 1e-4).astype(np.float32)


def run(audio: np.ndarray, emotion="neutral", seed=0, strength=1.0):
    nm = NaturalMotion(seed=seed, strength=strength)
    rots, blinks = [], []
    for i in range(0, len(audio), 1280):        # 80 ms chunks, as the microphone sends them
        nm.push(audio[i:i + 1280])
        while nm.frame < len(nm.db):
            r, b = nm.step(emotion, 1.0)
            rots.append(r)
            blinks.append(b)
    return np.array(rots), np.array(blinks)


def test_deterministic_and_bounded():
    a = speech_like(20)
    r1, b1 = run(a, seed=3)
    r2, b2 = run(a, seed=3)
    assert np.array_equal(r1, r2) and np.array_equal(b1, b2)
    assert (np.abs(r1) <= LIMITS + 1e-6).all()
    assert len(r1) == 20 * 25


def test_speech_moves_more_than_silence_and_motion_is_smooth():
    speech, _ = run(speech_like(30))
    silence, _ = run(np.random.default_rng(1).standard_normal(30 * SR).astype(np.float32) * 1e-4)
    assert speech.std(0)[0] > 2 * silence.std(0)[0]                 # nods in pitch
    assert 0.5 < speech.std(0).max() < 4.0                          # conversational range, degrees
    assert np.abs(np.diff(speech, axis=0)).max() < 1.5              # no jumps between frames (deg / 40 ms)


def test_blinks_come_at_phrase_ends_not_inside_speech():
    a = speech_like(30, pause_every=3.0)
    _, blinks = run(a)
    assert 3 <= blinks.sum() <= 12
    t = np.flatnonzero(blinks) / 25.0
    assert all(((x % 3.0) > 2.4 - 0.05) for x in t)                 # inside or at the start of a pause


def test_emotion_changes_energy_and_posture():
    a = speech_like(20)
    neutral, _ = run(a, "neutral")
    sad, _ = run(a, "sad")
    happy, _ = run(a, "happy")
    assert sad[:, 0].mean() > neutral[:, 0].mean() + 1.0            # sad looks down
    assert happy.std(0)[0] > sad.std(0)[0]                          # happy moves more


def test_strength_zero_like_off():
    r, _ = run(speech_like(5), strength=0.0)
    assert np.abs(r).max() < 1e-6


def test_mouth_relaxes_in_pauses_and_opens_before_speech():
    a = speech_like(12, pause_every=4.0)            # 0.6 s pauses at 3.4-4.0 s, 7.4-8.0 s, ...
    nm = NaturalMotion(seed=0, strength=0.0)
    w = []
    for i in range(0, len(a), 1280):
        nm.push(a[i:i + 1280])
        while nm.frame < len(nm.db) - 2:            # the engine has ~2 frames of look-ahead audio
            nm.step()
            w.append(nm.silent_weight)
    w = np.array(w)
    t = np.arange(len(w)) / 25.0
    assert w[(t > 1.0) & (t < 3.0)].max() < 0.2     # speaking: speaking rest
    assert w[(t > 3.85) & (t < 3.95)].max() > 0.3   # pause: relaxing towards the silent rest
    assert w[(t > 4.08) & (t < 4.3)].max() < 0.2    # reopened as speech resumes
