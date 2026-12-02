# Any portrait, any voice, more natural motion — 2 December 2026

Three problems were reported after the supervisor demonstration:

1. results were good only on the user's own portrait; on other portraits "very bad";
2. opening the website used GPU credits even when nothing was being animated;
3. the motion did not look like a person talking ("feels like talking to an AI").

All three were measured, fixed and measured again. The model checkpoint (`ph_aug`) is unchanged.

## 1. Credits: CPU front end, on-demand GPU engine

**Cause.** Pages, `/api/info` and the engine all ran on the L40S function, and the Studio and sidebar poll `/api/info` every 20 s, so an open tab kept the GPU worker alive indefinitely.

**Fix** (`modal/apps/serve.py`, `backend/api/web.py`, `backend/api/pages.py`):

- `web` is a quarter-core CPU container. It serves the site, the diagnostics client and a GPU-free `/api/info`, which reports the engine's address and whether a GPU worker is running, without starting one.
- `engine` is the GPU function. It starts only when a live session or an MP4 export begins, and stops 120 s after its last request.

**Measured on the deployment** (Modal workspace `abdulmat40`):

| Situation | Result |
|---|---|
| Browsing | 0 GPU workers |
| First session after idle | ready 28–31 s after Start (GPU cold start) |
| Warm session | ready 2.4 s (3.8 s with mouth calibration, below) |
| After the last request | worker stopped after 149 s |

## 2. Any portrait

**Evaluation** (`modal/apps/portrait_eval.py`, `evaluation/benchmarks/portrait_eval.py`).

Portraits (12):

- 4 MEAD validation actors;
- the user's portrait;
- the face from the user's failing export (`emostream-1794931603303.mp4`, frame 0);
- 6 LivePortrait example sources (MIT): photos with an open smile, parted lips, a closed mouth with a moustache, and a child; two paintings.

Voices (3): the user's 26 s recording, and 8 s each from a female (W026) and a male (M024) validation actor.

Method:

- Every portrait is animated through the live engine (TensorRT, per-frame streaming, emotion strength 1.5), unpaced, without frame skipping.
- 106 landmarks per frame are taken from each render, and the speech is phoneme-aligned.
- The inner-lip gap at the centre of each sound class is compared with real speakers (MEAD validation reference).
- Renders on A10G. Mouth shape does not depend on the GPU.

**Cause.**

- The model predicts lip motion relative to MEAD's rest mouth, which is slightly parted.
- The engine added that motion to whatever mouth the photo had.
- On closed-mouth photos the model's closing movements pressed the lips shut, and they stayed pressed through the vowels: 96–100 % of vowels on four of the portraits, and 65 % on average.
- The earlier fix (closing open mouths) does nothing for these faces.
- A fixed rest opening is not enough either: the same motion opens some faces and presses others (the child, the paintings).

**Fix: per-portrait mouth calibration** (`emostream/engine/mouth_calibration.py`, `Runtime.register(mouth_probes=…)`). Closed loop, with the renderer's own 203-point landmarks.

1. The model's mean articulation for open vowels and for /p b m/ is measured once on the validation speakers (`probe_deltas` → `/models/emostream/ph_aug/mouth_probes.npz`).
2. At registration, both are rendered on the portrait. From the result, two numbers are solved: the rest opening (via LivePortrait's lip-retargeting network) and the articulation gain. The targets are /p b m/ at lip ratio 0.03 and open vowels at 0.22, taken from the portraits that animated correctly. The result is verified with one more render.
3. A relaxed silent rest mouth (ratio 0.06) is calibrated too. In pauses of at least 280 ms the engine cross-fades to it, and it reopens about 80 ms before speech resumes.
4. Cost: about 1.4 s once per session.

**Final setting.** The speaking rest is capped at lip ratio 0.21, with the gain lowered instead when the cap binds; the reason is in "Emotion" below.

**Results with the final setting** (12 portraits; "pressed" = inner-lip gap < 0.03 at a vowel):

| Voice | Lips pressed during vowels | Mouth error vs real speakers (mean / worst portrait) |
|---|---|---|
| User (male, 26 s) | 65 % → **6 %** | 0.136 / 0.165 → **0.069 / 0.115** |
| W026 (female, 8 s) | 75 % → **2 %** | 0.140 / 0.161 → **0.075 / 0.117** |
| M024 (male, 8 s) | 69 % → **11 %** | 0.134 / 0.158 → **0.071 / 0.113** |

The open-vowel minus /p b m/ contrast (real 0.131) rose from 0.034 to 0.069 on the user's voice and from 0.001 to 0.122 on W026. On M024 it reads 0.010: the 8 s clip has very few open vowels, so this single figure is noisy.

Variants tried on the way, all measured on the user's voice:

| Variant | Mean error | Pressed vowels |
|---|---|---|
| Fixed rest 0.10 | 0.117 | 48 % |
| Fixed rest 0.15 | 0.096 | 37 % |
| Fixed rest 0.20 | 0.076 | 19 % |
| Closed-loop rest only (0.15) | 0.087 | 23 % |
| Rest + articulation gain 1.3–1.6 without calibration | — | 33–37 % (more pressing) |
| First joint solver | rejected | measurement saturates at "fully closed" |

## 3. More natural motion

**Measured problem.** The renders' head moved less than real MEAD speakers, who were asked to keep still:

| | Renders | Real MEAD speakers |
|---|---|---|
| Head-centre variation (in eye distances) | 0.013 | 0.031 |
| Head roll (standard deviation) | 0.20° | 0.34° |

The model's pose output is a regression average.

**Fix** (`emostream/engine/natural_motion.py`). A speech-driven layer on top of the model, using only the audio the engine already has, so it adds no delay:

- nods on stressed syllables (onsets in the loudness envelope);
- slow head drift and small re-orientations at the start of each phrase;
- breathing sway in pauses;
- emotion styles: happy, surprised and angry move more; sad less and looks slightly down;
- blinks at phrase ends.

Head rotation is hard-limited to 5° / 6° / 3.5° (pitch / yaw / roll); renders at 8° were checked for artefacts.

**Result** (same 12 portraits):

| Voice | Head-centre variation | Head roll |
|---|---|---|
| User | 0.013 → 0.041 | 0.20° → 0.75° |
| W026 | 0.027 → 0.048 | 0.28° → 0.58° |
| M024 | 0.021 → 0.040 | 0.28° → 0.46° |

Mouth measurements were unaffected (user voice: 5 % pressed vowels, error 0.064).

## Live (deployed L40S, headless Chromium)

Browser test with the user's recording as microphone (`studio_e2e.py`), final deployment: 18/18 checks on each of three portraits, plus 9/9 audio-file checks.

| Portrait | Server latency p50 / p95 | Frames skipped | Voice and lips within 80 ms |
|---|---|---|---|
| User's | 206 / 325 ms | 3 / 526 | 95.3 % |
| Man from the failing export | 210 / 292 ms | 3 / 528 | 96.1 % |
| Closed mouth with moustache (LivePortrait s12) | 204 / 239 ms | 3 / 531 | 99.4 % |

Startup: about 28 s on a cold GPU; 3.9–4.7 s warm, of which about 1.4 s is the mouth calibration.

The engine reports the calibration in `ready.session.portrait` (`mouth_calibrated`, `rest_ratio`, `articulation_gain`).

## Emotion: why the speaking rest is capped

The standard evaluation (80 MEAD validation clips, per-frame streaming, emotion strength 1.5, A10G; `modal/apps/evaluate.py`) found that uncapped calibration lowered emotion macro-F1 from 0.777 to 0.661. Neutral speech was read as happy (8 of 16 clips) or angry (4): a speaking rest held open up to lip ratio 0.31, with teeth showing, reads as a smile.

Each change was measured on its own, then the cap was swept:

| Configuration | Emotion F1 | Neutral F1 | ArcFace | Pressed vowels (12 portraits) |
|---|---|---|---|---|
| 17 Nov `ph_aug` | 0.777 | — | 0.876 | 65 % |
| + head motion only | 0.823 | 0.72 | 0.874 | — |
| + mouth calibration only | 0.669 | 0.22 | 0.866 | — |
| both, no cap | 0.661 | 0.22 | 0.866 | 5 % |
| both, cap 0.12 | 0.720 | 0.40 | 0.881 | 26 % |
| both, cap 0.15 | 0.720 | 0.40 | 0.876 | 16 % |
| both, cap 0.18 | 0.708 | 0.40 | 0.871 | 7 % |
| **both, cap 0.21 (deployed)** | **0.708** | 0.40 | **0.870** | **6 %** |

Cap 0.21 is the most open rest that meets the target (F1 ≥ 0.70). For reference, real MEAD video measured with the same classifier scores 0.73.

The 0.823 of "head motion only" comes with the old closed mouth, which is what pressed the lips on other portraits; the classifier rewards a closed mouth for "neutral". Lowering the /p b m/ target instead (0.01) did not help emotion (F1 0.673) and brought back pressing (14 %).

## Standard quality measures (deployed configuration)

80 MEAD validation clips, same settings as the 17 Nov evaluation, validation actors only:

| Measure | 17 Nov `ph_aug` | 2 Dec (deployed) | Real video |
|---|---|---|---|
| SyncNet LSE-C / LSE-D (42 scorable clips) | 5.08 / 9.15 | 4.95 / 9.28 | 5.78 / 8.69 |
| Emotion macro-F1 (target ≥ 0.70) | 0.777 | 0.708 | 0.73 |
| ArcFace identity (target ≥ 0.80) | 0.876 | 0.870 | 0.754 |

The SyncNet difference (−0.13) is within the measurement's noise: the clip standard deviation is about 1.09, so the standard error of the mean is about 0.17. On these MEAD clips SyncNet is unchanged within error; it was not measured on the other portraits. The emotion figure is lower than on 17 Nov, for the reason above, and still meets the target.

## Not done / limits

- No human ratings; "natural" is supported by the measurements above and by visual review of the renders, not by a user study.
- The voices are three speakers (two male, one female), all English; very high-pitched voices, singing and other languages were not tested.
- Very small faces in a large photo and strong profile views were not in the set. Cartoons were not tested for lip sync (the face detector may not find them).
- Teeth are visible more often than in real speech on some faces (the renderer's teeth are generated, not the photo's).
- Head motion is rule-based, driven by loudness; it does not know about meaning or questions.

## Demonstration videos (local, `outputs/demo_dec2/`, not committed)

Before and after, side by side, with the user's voice: `1_closed_mouth_photo_before_after.mp4`, `2_moustache_portrait_before_after.mp4`, `3_user_portrait_before_after.mp4`. These were rendered before the rest cap; the deployed setting is very slightly less open.

## Cost

About $16 in `abdulmat40`, estimated from GPU minutes:

- about 25 portrait-evaluation runs (renders and landmarks);
- mouth probes;
- 9 MEAD evaluations;
- deployments and live tests.
