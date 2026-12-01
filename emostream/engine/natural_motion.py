"""Speech-driven head motion and blink timing, added on top of the behaviour model.

The behaviour model is trained with a regression loss on MEAD, a studio corpus with frontal,
fairly still speakers, so its head-pose output is small and smooth: the averaging of many
possible motions. People who talk to us move their heads in step with what they say: small
nods on stressed syllables, a slow drift and turn between phrases, stillness in pauses, and
blinks that cluster at phrase boundaries. This module adds that layer, driven only by the
audio's loudness envelope (no extra model, no extra delay: it reads the audio the engine has
already received when it emits a frame).

Components, all in degrees of head rotation (pitch, yaw, roll), smooth by construction:

* **nods**: a syllable onset (a rise of the smoothed loudness envelope) starts a 360 ms
  down-and-back pitch pulse whose size follows how strong the onset is;
* **drift**: slowly wandering yaw / pitch / roll (Ornstein-Uhlenbeck, time constant ~2.5 s),
  larger while speaking than in pauses;
* **phrase turns**: at the start of a phrase the head eases towards a new small yaw / roll
  offset, as speakers re-orient between phrases;
* **breathing**: a 0.25 Hz pitch sway in pauses;
* **emotion**: happy / surprised / angry move more, sad less and looks slightly down;
* **blinks**: a blink at the end of a phrase (when none happened in the last 1.2 s), in
  addition to the background schedule.

Amplitudes are kept inside what conversational speakers do (head rotation standard deviation
of roughly 1-4 degrees while talking) and hard-limited, so the renderer never has to turn the
portrait far from its photographed pose.
"""
from __future__ import annotations

import math

import numpy as np

SAMPLES_PER_FRAME = 640
FPS = 25

# Emotion -> (motion energy scale, pitch offset in degrees; positive pitch = head down)
EMOTION_STYLE = {"neutral": (1.0, 0.0), "happy": (1.25, -0.6), "surprised": (1.2, -1.2),
                 "angry": (1.15, 0.4), "sad": (0.65, 1.8)}
LIMITS = np.array([5.0, 6.0, 3.5], dtype=np.float32)   # |pitch|, |yaw|, |roll| in degrees


def _nod_kernel(n: int = 9) -> np.ndarray:
    """Down-and-back pulse: quick dip, slower return (frames at 25 fps)."""
    x = np.arange(n, dtype=np.float32)
    k = np.sin(np.pi * np.clip(x / 3.0, 0, 1) / 2) * np.exp(-np.clip(x - 3.0, 0, None) / 2.4)
    return k / k.max()


class NaturalMotion:
    """Per-frame head-rotation offsets and blink triggers from the audio loudness envelope.

    ``push(audio)`` with the same 16 kHz samples the engine receives; ``step(frame, emotion,
    intensity)`` once per emitted frame, in order. Deterministic for a given seed.
    """

    def __init__(self, seed: int = 0, strength: float = 1.0):
        self.rng = np.random.default_rng(seed + 7919)
        self.strength = float(strength)
        self.buf = np.zeros(0, dtype=np.float32)
        self.db: list[float] = []             # loudness per 40 ms frame, dBFS
        self.noise = -60.0                    # running noise floor estimate
        self.peak = -20.0                     # running speech level estimate
        self.smooth = -80.0
        self.prev_smooth = -80.0
        self.last_onset = -100
        self.speaking = False
        self.quiet_frames = 100
        self.speech_frames = 0
        self.drift = np.zeros(3, dtype=np.float32)
        self.target = np.zeros(3, dtype=np.float32)
        self.offset = np.zeros(3, dtype=np.float32)
        self.nods: list[tuple[int, float]] = []
        self.kernel = _nod_kernel()
        self.frame = 0
        self.last_blink = -100
        self.style = np.zeros(3, dtype=np.float32)
        # 0 while speaking, 1 in a pause (>= 280 ms quiet, nothing in the next 80 ms), smoothed
        self.silent_weight = 1.0

    # ---- audio ----------------------------------------------------------------
    def push(self, audio: np.ndarray) -> None:
        self.buf = np.concatenate([self.buf, np.asarray(audio, dtype=np.float32).reshape(-1)])
        while len(self.buf) >= SAMPLES_PER_FRAME:
            f, self.buf = self.buf[:SAMPLES_PER_FRAME], self.buf[SAMPLES_PER_FRAME:]
            self.db.append(20.0 * math.log10(float(np.sqrt(np.mean(f * f))) + 1e-6))

    def _level(self, k: int) -> float:
        if not self.db:
            return -80.0
        return self.db[min(k, len(self.db) - 1)]

    # ---- per frame --------------------------------------------------------------
    def step(self, emotion: str = "neutral", intensity: float = 1.0) -> tuple[np.ndarray, bool]:
        """Rotation offset (pitch, yaw, roll) in degrees for the next frame, and whether a
        phrase-end blink should start now."""
        k = self.frame
        self.frame += 1
        db = self._level(k)
        # adaptive noise floor and speech level (fast down / slow up, and the reverse)
        self.noise = min(db, self.noise + 0.05) if db > self.noise else 0.7 * self.noise + 0.3 * db
        if db > self.noise + 10:
            self.peak = max(db, self.peak - 0.02) if db > self.peak else 0.995 * self.peak + 0.005 * db
        active = db > max(self.noise + 12.0, self.peak - 30.0)
        loud = float(np.clip((db - (self.peak - 30.0)) / 30.0, 0.0, 1.0))

        # speech state with hysteresis (a pause is >= 280 ms of quiet)
        blink = False
        if active:
            if not self.speaking and self.quiet_frames >= 7:
                self._new_phrase()
            self.speaking = True
            self.quiet_frames = 0
            self.speech_frames += 1
        else:
            self.quiet_frames += 1
            if self.speaking and self.quiet_frames == 7:
                self.speaking = False
                if self.speech_frames > 12 and k - self.last_blink > 30:
                    blink = self.rng.random() < 0.7
                self.speech_frames = 0
        if blink:
            self.last_blink = k

        # mouth rest: open just before speech (look-ahead frames are available), relax in pauses
        ahead = any(self._level(j) > max(self.noise + 12.0, self.peak - 30.0) for j in range(k, min(k + 3, len(self.db))))
        target_w = 0.0 if (active or ahead or self.quiet_frames < 7) else 1.0
        self.silent_weight += (target_w - self.silent_weight) * (0.55 if target_w == 0.0 else 0.15)

        energy, pitch_bias = EMOTION_STYLE.get(emotion, (1.0, 0.0))
        energy = 1.0 + (energy - 1.0) * intensity
        s = self.strength * energy

        # syllable onsets -> nods
        self.prev_smooth, self.smooth = self.smooth, 0.6 * self.smooth + 0.4 * db
        rise = self.smooth - self.prev_smooth
        if active and rise > 2.5 and k - self.last_onset >= 5:
            self.last_onset = k
            amp = (0.7 + 1.6 * loud) * min(1.0, rise / 8.0)
            self.nods.append((k, amp * (1.0 if self.rng.random() < 0.8 else -0.6)))
        self.nods = [(t0, a) for t0, a in self.nods if k - t0 < len(self.kernel)]
        nod = sum(a * self.kernel[k - t0] for t0, a in self.nods)

        # slow drift (OU), larger while speaking
        dt = 1.0 / FPS
        tau = 2.5
        sigma = np.array([0.8, 1.3, 0.6], dtype=np.float32) * (1.0 if self.speaking else 0.45)
        self.drift += (-self.drift / tau) * dt + sigma * math.sqrt(2 * dt / tau) * self.rng.standard_normal(3).astype(np.float32)

        # ease towards the phrase offset (time constant ~0.6 s)
        self.offset += (self.target - self.offset) * (1 - math.exp(-dt / 0.6))

        # breathing in pauses
        breath = 0.0 if self.speaking else 0.25 * math.sin(2 * math.pi * 0.25 * k / FPS)

        # emotion pitch bias, eased
        self.style += (np.array([pitch_bias * intensity, 0, 0], dtype=np.float32) - self.style) * (1 - math.exp(-dt / 0.8))

        rot = np.array([nod * 1.0 + breath, 0.15 * nod, 0.0], dtype=np.float32)
        rot = s * (rot + self.drift + self.offset) + min(1.0, self.strength) * self.style
        return np.clip(rot, -LIMITS, LIMITS), blink

    def _new_phrase(self) -> None:
        self.target = (self.rng.standard_normal(3) * np.array([0.6, 1.8, 0.9])).astype(np.float32)
