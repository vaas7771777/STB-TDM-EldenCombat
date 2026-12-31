"""Bake standalone user-provided animations to a separate Tarnished ERAN bank."""
import argparse
import importlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile

import numpy as np
from hk2014_motion import Pack2014

TARNISHED = Path(os.environ.get("TARNISHED_DIR", "E:/games/SkyrimTSW/EldenRingSandbox/tarnished"))
JOINTS = ["Pelvis", "Spine", "Spine1", "Spine2", "Neck", "Head"]
for chain in (("Clavicle", "UpperArm", "Forearm", "Hand"), ("Thigh", "Calf", "Foot", "Toe0")):
    JOINTS += [side+bone for side in ("L_", "R_") for bone in chain]
JOINTS += ["R_Weapon", "L_Weapon"]
JOINTS += [side+"Finger"+n for side in ("L_", "R_") for n in ("0", "01", "02", "1", "2", "21", "22")]
ORIENTED = ["Head", "R_Weapon", "L_Weapon"]


def tarnished_decoder(root):
    folder = (root/"tools").resolve()
    # Skyrim's reader is also named hkx. Keep both import orders usable.
    saved = {name: sys.modules.pop(name, None) for name in ("hkanim", "hkx")}
    sys.path.insert(0, str(folder))
    try:
        modules = [importlib.import_module(name) for name in saved]
        if any(Path(m.__file__).resolve().parent != folder for m in modules):
            raise ImportError("conflicting hkanim/hkx modules, use a fresh Python process")
        return modules
    finally:
        sys.path.pop(0)
        for name, old in saved.items():
            sys.modules.pop(name, None)
            if old is not None:
                sys.modules[name] = old


def unit(q):
    length = np.linalg.norm(q, axis=-1, keepdims=True)
    if not np.all(np.isfinite(length) & (np.abs(length-1) < .02)):
        raise ValueError("invalid joint quaternion")
    return q/length


def rotate(q, v):
    t = 2*np.cross(q[..., :3], v)
    return v+q[..., 3:]*t+np.cross(q[..., :3], t)


def multiply(a, b):
    x, y = a[..., :3], b[..., :3]
    return np.concatenate((a[..., 3:]*y+b[..., 3:]*x+np.cross(x, y),
                           a[..., 3:]*b[..., 3:]-np.sum(x*y, axis=-1, keepdims=True)), axis=-1)


def model_space(local, parents):
    result = local.copy()
    for i, p in enumerate(parents):
        if p >= 0:
            rotation = result[:, p, 3:]
            result[:, i, :3] = result[:, p, :3]+rotate(rotation, local[:, i, :3])
            result[:, i, 3:] = multiply(rotation, local[:, i, 3:])
    return result


def resample(keys, frames):
    # Interpolate in local space, with shortest-arc rotation and exact endpoints.
    t = np.linspace(0, len(keys)-1, frames)
    lo = t.astype(int)
    a, b = keys[lo], keys[np.minimum(lo+1, len(keys)-1)]
    f = (t-lo)[:, None, None]
    qa, qb = a[..., 3:], b[..., 3:]
    dot = (qa*qb).sum(axis=-1, keepdims=True)
    qb = np.where(dot < 0, -qb, qb)
    angle = np.arccos(np.clip(abs(dot), 0, 1))
    sine = np.sinc(angle/np.pi)
    def weight(x):
        return x*np.sinc(x*angle/np.pi)/sine
    q = unit(weight(1-f)*qa+weight(f)*qb)
    return np.concatenate(((1-f)*a[..., :3]+f*b[..., :3], q), axis=-1)


def load_rig(raw, decoder, mapping):
    if raw[4:8] == b"TAG0":
        names, parents, rest = decoder.skeleton(raw)
        rest = [(*p, *q) for p, q in rest]
        version = 2018
    else:
        names, parents, rest = Pack2014(raw).rig()
        version = 2014
    rest = np.array(rest, dtype=float)
    if not (1 <= len(names) <= 4096 and len(parents) == len(names) and rest.shape == (len(names), 7)
            and all(-1 <= p < i for i, p in enumerate(parents)) and np.isfinite(rest).all()):
        raise ValueError("invalid skeleton hierarchy or reference pose")
    rest[:, 3:] = unit(rest[:, 3:])
    if not isinstance(mapping, dict) or set(mapping)-set(JOINTS):
        raise ValueError("expected canonical Tarnished joint names as mapping keys")
    targets = [mapping.get(j, j) for j in JOINTS]
    missing = [j for j in targets if names.count(j) != 1]
    if missing or len(set(targets)) != len(targets):
        raise ValueError(f"missing or ambiguous skeleton joints: {missing}. Supply --map, do not guess grips")
    return version, names, parents, rest, [names.index(j) for j in targets]


def load_clip(raw, rig, decoder, hkx):
    version, names, parents, rest, lookup = rig
    if (raw[4:8] == b"TAG0") != (version == 2018):
        raise ValueError("skeleton and clip use different HKX families")
    if version == 2014:
        duration, indices, tracks, motion = Pack2014(raw).animation(decoder)
    else:
        animation = decoder.Animation(raw)
        duration, indices = animation.duration, animation.bones
        tracks = np.array([[(*p, *q) for p, q in animation.sample(i)] for i in range(animation.frames)])
        motion = hkx.root_motion(raw)
        motion = None if motion is None else np.asarray(motion[1])
    if not (0 < duration <= 600 and len(indices) and len(indices) == len(set(indices))
            and min(indices) >= 0 and max(indices) < len(names)
            and tracks.shape == (len(tracks), len(indices), 7) and len(tracks) >= 2
            and np.isfinite(tracks).all()):
        raise ValueError("invalid timeline, transform or track binding")
    frames = max(1, round(duration*30))+1
    if max(frames, len(tracks))*len(names) > 4_000_000:
        raise ValueError("clip exceeds pose budget")
    tracks = tracks.astype(float)
    tracks[..., 3:] = unit(tracks[..., 3:])
    local = np.broadcast_to(rest, (len(tracks), *rest.shape)).copy()
    local[:, indices] = tracks
    if motion is not None and (motion.ndim != 2 or motion.shape[1] != 4 or
                               not len(motion) or not np.isfinite(motion).all()):
        raise ValueError("invalid root motion")
    posed = model_space(resample(local, frames), parents)[:, lookup]
    # Mirror each basis vector separately, as in Tarnished's bake_anims.py.
    axes = posed[:, [JOINTS.index(j) for j in ORIENTED], 3:]
    basis = rotate(axes[:, :, None], np.eye(3)).reshape(frames, -1, 3)
    samples = np.concatenate((posed[:, :, :3], basis), axis=1)*[1., 1., -1.]
    if not np.isfinite(samples.astype("<f4")).all():
        raise ValueError("invalid model-space samples")
    source = dict(names=names, parents=parents, rest=rest, local=local, indices=lookup,
                  duration=duration, motion=motion if motion is not None else np.empty((0, 4)))
    return samples.astype("<f4"), source


def label(text):
    data = text.encode("utf8")
    if not 0 < len(data) <= 255 or any(c in text for c in "\r\n\0"):
        raise ValueError(f"invalid ERAN name: {text!r}")
    return bytes([len(data)])+data


def build(skeleton, clips, out, *, mapping=None, blend=0., tarnished=TARNISHED):
    if out.exists() or out.resolve() == tarnished.resolve():
        raise ValueError("use a new output directory, never the active sandbox")
    if not clips or len({p.stem.casefold() for p in clips}) != len(clips) or not 0 <= blend <= 300:
        raise ValueError("need unique clip names and a finite blend in frames (0..300)")
    decoder, hkx = tarnished_decoder(tarnished)
    rig = load_rig(skeleton.read_bytes(), decoder, mapping or {})
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        bank = Path(temp)/"bank"
        (bank/"assets").mkdir(parents=True)
        summary = []
        with (bank/"assets/player_anims.bin").open("wb") as stream:
            stream.write(struct.pack("<4sIII", b"ERAN", len(JOINTS), len(ORIENTED), len(clips)))
            for joint in JOINTS+ORIENTED:
                stream.write(label(joint))
            for i, clip in enumerate(clips):
                samples, source = load_clip(clip.read_bytes(), rig, decoder, hkx)
                stream.write(label(clip.stem)+struct.pack("<fI", blend, len(samples)))
                stream.write(samples.tobytes())
                path = f"source-{i:03}.npz"
                np.savez_compressed(bank/path, **source)
                root = source["motion"]
                if len(root):
                    ticks = np.linspace(0, len(root)-1, len(samples))
                    xyz = np.stack([np.interp(ticks, np.arange(len(root)), v) for v in root[:, :3].T], axis=1)
                    ((xyz-xyz[0])*[1., 1., -1.]).astype("<f4").tofile(bank/f"root-{i:03}.bin")
                summary.append(dict(name=clip.stem, source=path, frames=len(samples),
                                    duration=source["duration"], root_samples=len(source["motion"])))
        (bank/"clips.txt").write_text("".join(p.stem+"\n" for p in clips), encoding="utf8")
        (bank/"bank.json").write_text(json.dumps(dict(havok=rig[0], fps=30, clips=summary),
                                                 indent=2, ensure_ascii=False), encoding="utf8")
        bank.rename(out)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skeleton", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tarnished", type=Path, default=TARNISHED)
    parser.add_argument("--map", type=Path, help="JSON object, Tarnished name -> input bone")
    parser.add_argument("--blend", type=float, default=0., help="blend frames at 30 Hz")
    parser.add_argument("clips", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        mapping = json.loads(args.map.read_text(encoding="utf-8-sig")) if args.map else {}
        for entry in build(args.skeleton, args.clips, args.out, mapping=mapping,
                           blend=args.blend, tarnished=args.tarnished):
            print(entry)
    except (OSError, ValueError, KeyError, IndexError, struct.error, NotImplementedError) as exc:
        parser.error(str(exc))
