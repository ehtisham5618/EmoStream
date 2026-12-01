"""How well the live engine generalises across portraits: one recording, many faces.

Every portrait in ``/data/portrait_eval/portraits`` is animated with the same speech recording
through the live engine (same checkpoint, per-frame streaming, TensorRT, emotion strength 1.5),
unpaced and without frame skipping, so the output depends only on the portrait and the variant.
Then 106 landmarks per frame are measured (``phonemes.recording_landmarks``) and the recording is
transcribed and phoneme-aligned once (``phonemes.align_recording``); the local scorer
``evaluation/benchmarks/portrait_eval.py`` compares mouth shapes per sound class with real speakers.

Variants are engine options only (no retraining): how an open mouth is closed before animating,
and how the portrait's rest pose is normalised.

    MODAL_PROFILE=abdulmat40 modal run modal/apps/portrait_eval.py --upload <local dir>
    MODAL_PROFILE=abdulmat40 modal run modal/apps/portrait_eval.py --tag pe_base --variant '{}'
"""
from __future__ import annotations

import json
import os

import modal

import _common as C

app = modal.App("emostream-v2-portrait-eval")
# Landmarks and phoneme alignment come from the deployed phoneme app
# (`modal deploy modal/apps/phonemes.py`; idle deployed functions cost nothing).
PHONEMES = "emostream-v2-phonemes"
ROOT = f"{C.DATA}/portrait_eval"
AUDIO = f"{C.DATA}/user_test/voice16k.wav"
VOLS = {C.MODELS: C.models_vol, C.DATA: C.data_vol}

render_image = C.engine_image(extra_pip=("transformers==4.46.3",), tensorrt=True, env={"HF_HOME": f"{C.MODELS}/hf"})


@app.function(image=render_image, gpu="A10G", volumes=VOLS, timeout=3600)
def render(tag: str, variant: dict, run: str = "ph_aug", names: list[str] | None = None,
           audio: str = AUDIO) -> list[dict]:
    """Renders every portrait (or ``names``) with the recording. ``variant`` keys:
    close_mouth (bool), lip_target (float or None), lip_strength (float), emotion_gain (float),
    behaviour_kw (dict, passed to EmoStreamBehaviour), register_kw (dict, passed to Runtime.register)."""
    import subprocess

    import imageio
    import librosa
    import torch

    from emostream.engine.behaviour_emostream import EmoStreamBehaviour
    from emostream.engine.runtime import Runtime
    from emostream.engine.session import AvatarSession, stream_file
    from emostream.models import BehaviourNet

    os.chdir(C.REPO)
    rt = Runtime(C.ensure_checkpoints(tensorrt=True), tensorrt=True)
    net = BehaviourNet.load(torch.load(f"{C.MODELS}/emostream/{run}/model.pt", map_location="cpu", weights_only=False))
    gain = float(variant.get("emotion_gain", 1.5))
    bkw = dict(variant.get("behaviour_kw", {}))

    def factory(runtime, av, timeline):
        return EmoStreamBehaviour(runtime, av, timeline, net, emotion_gain=gain, hop=1, slot=4, **bkw)

    probes = None
    if variant.get("mouth_cal"):
        import numpy as np

        from emostream.engine import mouth_calibration as MC

        probes = dict(np.load(f"{C.MODELS}/emostream/{run}/mouth_probes.npz"))
        MC.TARGET_BILABIAL = float(variant.get("target_bilabial", MC.TARGET_BILABIAL))
        MC.TARGET_VOWEL = float(variant.get("target_vowel", MC.TARGET_VOWEL))
        if "rest_max" in variant:
            MC.REST_RANGE = (MC.REST_RANGE[0], float(variant["rest_max"]))
    wav, _ = librosa.load(audio, sr=16000, mono=True)
    pdir = f"{ROOT}/portraits"
    files = sorted(os.listdir(pdir))
    if names:
        files = [f for f in files if os.path.splitext(f)[0] in names]
    out_dir = f"{ROOT}/{tag}"
    os.makedirs(out_dir, exist_ok=True)
    results = []
    for fname in files:
        name = os.path.splitext(fname)[0]
        try:
            avatar = rt.register(f"{pdir}/{fname}", close_open_mouth=bool(variant.get("close_mouth", True)),
                                 lip_target=variant.get("lip_target"), lip_strength=float(variant.get("lip_strength", 1.0)),
                                 mouth_probes=probes, **variant.get("register_kw", {}))
        except Exception as e:  # noqa: BLE001 - e.g. no face found
            results.append({"portrait": name, "error": f"{type(e).__name__}: {e}"})
            continue
        session = AvatarSession(rt, avatar, factory, emotion="neutral", intensity=1.0, size=512,
                                portrait_consent=True, audio_consent=True, max_latency_ms=None)
        tmp = f"/tmp/{name}.mp4"
        writer = imageio.get_writer(tmp, fps=25, codec="libx264", quality=8, macro_block_size=1)
        n = 0
        for fr in stream_file(session, wav, chunk_ms=200, paced=False):
            if fr.rgb is not None:
                writer.append_data(fr.rgb)
                n += 1
        writer.close()
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", tmp, "-i", audio, "-map", "0:v", "-map", "1:a",
                        "-c:v", "copy", "-c:a", "aac", "-shortest", f"{out_dir}/{name}.mp4"], check=True)
        results.append({"portrait": name, "frames": n, "lip_open_ratio": round(float(avatar.lip_ratio), 4),
                        "mouth_open": bool(avatar.mouth_open), "closed_automatically": avatar.lip_delta is not None,
                        "rest_ratio_before": getattr(avatar, "rest_ratio_before", None),
                        "rest_ratio": getattr(avatar, "rest_ratio", None), "rest_steps": getattr(avatar, "rest_steps", None),
                        "mouth_calibration": getattr(avatar, "mouth_calibration", None)})
        print(json.dumps(results[-1]), flush=True)
    with open(f"{out_dir}/render.json", "w") as f:
        json.dump({"variant": variant, "run": run, "portraits": results}, f, indent=1)
    C.data_vol.commit()
    return results


@app.local_entrypoint()
def main(tag: str = "", variant: str = "{}", run: str = "ph_aug", upload: str = "", names: str = "",
         out: str = "outputs/portrait_eval", audio: str = ""):
    """``audio``: a path on the data volume (default: the user's recording); its alignment is
    cached as alignment.json (default audio) or alignment_<file name>.json."""
    audio = f"{C.DATA}/{audio}" if audio else AUDIO
    if upload:
        with C.data_vol.batch_upload(force=True) as b:
            for f in sorted(os.listdir(upload)):
                dest = "voices" if f.endswith(".wav") else "portraits"
                b.put_file(os.path.join(upload, f), f"/portrait_eval/{dest}/{f}")
        print("uploaded", sorted(os.listdir(upload)))
        if not tag:
            return
    os.makedirs(out, exist_ok=True)
    align_path = os.path.join(out, "alignment.json" if audio == AUDIO else
                              f"alignment_{os.path.splitext(os.path.basename(audio))[0]}.json")
    align_fn = modal.Function.from_name(PHONEMES, "align_recording")
    lm_fn = modal.Function.from_name(PHONEMES, "recording_landmarks")
    align_call = None if os.path.exists(align_path) else align_fn.spawn(audio)
    res = render.remote(tag, json.loads(variant), run, [n for n in names.split(",") if n] or None, audio)
    calls = [(r["portrait"], lm_fn.spawn(f"{ROOT}/{tag}/{r['portrait']}.mp4"))
             for r in res if "error" not in r]
    if align_call is not None:
        with open(align_path, "w", encoding="utf-8") as f:
            json.dump(align_call.get(), f, ensure_ascii=False)
    os.makedirs(os.path.join(out, tag), exist_ok=True)
    for name, c in calls:
        with open(os.path.join(out, tag, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(c.get(), f)
    with open(os.path.join(out, tag, "render.json"), "w", encoding="utf-8") as f:
        json.dump({"variant": json.loads(variant), "run": run, "audio": audio, "portraits": res}, f, indent=1)
    print(json.dumps(res, indent=1))


@app.function(image=modal.Image.debian_slim(python_version="3.11").pip_install("numpy==1.26.4"),
              volumes={C.DATA: C.data_vol, C.MODELS: C.models_vol}, timeout=1800, memory=16384)
def canonical_rest() -> dict:
    """Mean rest expression over the training actors (rest = median of the first three frames of
    each actor's neutral clips, exactly as ``emostream.training.data.actor_references``).
    Training actors only. Saved to /models/emostream/canonical_rest.npz."""
    import numpy as np

    packed = json.load(open(f"{C.DATA}/mead_v2/manifests/packed.json"))
    rests = {}
    for actor, info in sorted(packed["actors"].items()):
        if info["split"] != "train":
            continue
        z = np.load(info["pack"])
        ends = np.cumsum(z["lengths"])
        firsts = [z["exp"][s:s + 3] for s, emo in zip(ends - z["lengths"], z["emotions"].tolist()) if emo == "neutral"]
        if firsts:
            rests[actor] = np.median(np.concatenate(firsts, 0), 0)
    R = np.stack(list(rests.values()))
    np.savez(f"{C.MODELS}/emostream/canonical_rest.npz", exp=R.mean(0).astype(np.float32),
             std=R.std(0).astype(np.float32), actors=np.array(sorted(rests)))
    C.models_vol.commit()
    return {"actors": len(rests), "exp_mean": R.mean(0).round(5).tolist(), "exp_std": R.std(0).round(5).tolist()}


@app.local_entrypoint()
def rest():
    print(json.dumps(canonical_rest.remote()))


@app.function(image=render_image, gpu="T4", volumes=VOLS, timeout=1800, memory=16384)
def probe_deltas(run: str = "ph_aug") -> dict:
    """Mean articulation offsets of the model for open vowels and /p b m/ on the validation
    speakers (validation actors only; neutral emotion), lip keypoints only. Saved to
    /models/emostream/<run>/mouth_probes.npz for mouth calibration."""
    import numpy as np
    import torch

    from emostream.constants import LIP_KEYPOINTS
    from emostream.models import BehaviourNet
    from emostream.training.data import shift_features

    net = BehaviourNet.load(torch.load(f"{C.MODELS}/emostream/{run}/model.pt", map_location="cpu", weights_only=False)).eval()
    L = int(getattr(net.cfg, "lookahead", 0))
    packed = json.load(open(f"{C.DATA}/mead_v2/manifests/packed.json"))
    sums = {1: [], 5: [], 0: []}
    for actor, info in sorted(packed["actors"].items()):
        if info["split"] != "val":
            continue
        w = np.load(f"{C.DATA}/mead_v2/wavlm/{actor}.npz")
        ph = np.load(f"{C.DATA}/mead_v2/phonemes/{actor}.npz")
        z = np.load(info["pack"])
        ends = np.cumsum(w["lengths"])
        vends = np.cumsum(ph["lengths"])
        for i, (s, e) in enumerate(zip(ends - w["lengths"], ends)):
            if not w["valid"][i] or str(z["emotions"][i]) != "neutral":
                continue
            x = shift_features(w["wavlm"][s:e], L)
            emo = np.zeros((len(x), net.cfg.n_emotions), np.float32)
            emo[:, 0] = 1.0
            with torch.no_grad():
                _, _, parts = net(torch.from_numpy(x)[None].float(), torch.from_numpy(emo)[None], None, return_parts=True)
            art = parts["art"][0].numpy()
            vs, ve = vends[i] - ph["lengths"][i], vends[i]
            vis = ph["viseme"][vs:ve]
            n = min(len(vis), len(art))
            for k in sums:
                sel = vis[:n] == k
                if sel.any():
                    sums[k].append(art[:n][sel])
    mask = np.zeros(69, np.float32)
    for kp in LIP_KEYPOINTS:
        mask[kp * 3:kp * 3 + 3] = 1.0
    out = {name: (np.concatenate(sums[k], 0).mean(0) * mask).astype(np.float32)
           for name, k in (("bilabial", 1), ("open", 5), ("silence", 0))}
    np.savez(f"{C.MODELS}/emostream/{run}/mouth_probes.npz", **out)
    C.models_vol.commit()
    return {k: {"frames": int(sum(len(a) for a in sums[i])), "norm": float(np.linalg.norm(out[k]))}
            for k, i in (("bilabial", 1), ("open", 5), ("silence", 0))}


@app.function(image=render_image, gpu="A10G", volumes=VOLS, timeout=1800)
def probe_portraits(run: str = "ph_aug", lip_rest: float = 0.15) -> list[dict]:
    """Rendered lip ratios at rest, rest + /p b m/ offset and rest + open-vowel offset for every
    portrait (rest calibrated to ``lip_rest``, gain 1): the data the calibration targets come from."""
    import numpy as np

    from emostream.engine.behaviour_emostream import absolute_motion
    from emostream.engine.runtime import Runtime

    os.chdir(C.REPO)
    rt = Runtime(C.ensure_checkpoints(tensorrt=True), tensorrt=True)
    pr = dict(np.load(f"{C.MODELS}/emostream/{run}/mouth_probes.npz"))
    out = []
    for fname in sorted(os.listdir(f"{ROOT}/portraits")):
        av = rt.register(f"{ROOT}/portraits/{fname}", lip_rest=lip_rest)
        deg = rt.source_degrees(av)
        row = {"portrait": os.path.splitext(fname)[0], "rest": rt.rendered_lip_ratio(av)}
        for k in ("bilabial", "open"):
            row[k] = rt.rendered_lip_ratio(av, absolute_motion(av.x_s_info, deg, pr[k]))
        out.append(row)
        print(json.dumps(row), flush=True)
    return out


@app.local_entrypoint()
def probes(run: str = "ph_aug"):
    print(json.dumps(probe_deltas.remote(run)))
    print(json.dumps(probe_portraits.remote(run)))


@app.function(image=render_image, gpu="A10G", volumes=VOLS, timeout=900)
def pose_check(portrait: str = "user_portrait.png") -> dict:
    """Renders the portrait with +8 and -8 degrees of pitch, yaw and roll offset (sign check)."""
    import cv2
    import numpy as np

    from emostream.engine.behaviour_emostream import absolute_motion
    from emostream.engine.runtime import Runtime

    os.chdir(C.REPO)
    rt = Runtime(C.ensure_checkpoints(tensorrt=True), tensorrt=True)
    av = rt.register(f"{ROOT}/portraits/{portrait}")
    deg = rt.source_degrees(av)
    tiles = []
    for off in ([0, 0, 0], [8, 0, 0], [-8, 0, 0], [0, 8, 0], [0, 0, 8]):
        m = absolute_motion(av.x_s_info, deg, np.zeros(69, np.float32), pose_offset=np.array(off, np.float32))
        x_s, x_d = rt.keypoints_full_face(av, m)
        tiles.append(cv2.resize(rt.render_keypoints(av, x_s, x_d, 512), (256, 256)))
    ok, buf = cv2.imencode(".png", cv2.cvtColor(np.concatenate(tiles, 1), cv2.COLOR_RGB2BGR))
    return {"png": buf.tobytes()}


@app.local_entrypoint()
def pose(out: str = "outputs/pose_check.png"):
    open(out, "wb").write(pose_check.remote()["png"])
    print("saved", out, "tiles: rest | pitch+8 | pitch-8 | yaw+8 | roll+8")
