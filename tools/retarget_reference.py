"""Compare EC two-handed attacks with both c0000 HKX and Tarnished's baked ERAN data.

Run with Blender's Python in the STB workspace (requires elden_retarget_all,
the local ER reader, c0000 bundles, calibration and assets/player_anims.bin).
One representative per action, excluding intros. Distances are percentages
of shoulder-elbow-wrist length, not mesh clearances. The optional candidate
root may be sparse. Only matching representatives appear under "candidate".
Example: retarget_reference.py --class Greatsword --out report.json
Pass --candidate <mod root> to measure replacement clips alongside active ones.
"""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

import numpy as np

from hkx_profiles import OAR, sources, winner
from hkx_reader import Clip, Pack

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import elden_retarget_all as a

u = a.u
er = u.ER
CLASSES = [name for name, (_, two) in a.CLASSES.items() if two]
JOINTS = ("Spine1", "Spine2", "Neck", "L_UpperArm", "L_Forearm", "L_Hand",
          "R_UpperArm", "R_Forearm", "R_Hand")
SKY = {bone: er.S_IDX[name] for name, bone in er.BODY.items() if bone in JOINTS}


def baked(path):
    """Rust anim.rs stores joints then three axes per oriented bone (bake_anims.py)."""
    with path.open("rb") as f:
        def name():
            return f.read(f.read(1)[0]).decode()

        magic, n, oriented, count = struct.unpack("<4sIII", f.read(16))
        if magic != b"ERAN" or n == 0:
            raise ValueError(f"unrecognised Bevy data: {path}")
        joints = [name() for _ in range(n)]
        for _ in range(oriented):
            name()
        stride = n * 3 + oriented * 9
        clips = {}
        for _ in range(count):
            key = name()
            blend, frames = struct.unpack("<fI", f.read(8))
            samples = np.frombuffer(f.read(4 * stride * frames), "<f4").reshape(frames, stride)
            # Bevy +X left, +Y up, +Z forward -> Skyrim +X right, +Y forward, +Z up.
            xyz = samples[:, :n*3].reshape(frames, n, 3)[:, :, [0, 2, 1]]
            clips[key] = (blend, xyz * [-1., 1., 1.])
        if f.read(1) or len(clips) != count:
            raise ValueError("unexpected ERAN length or duplicate clips")
    return joints, clips


def measures(points, lookup):
    """Compare bone centre lines. The spine is the polyline Spine1-Spine2-Neck."""
    low, mid, top, ls, le, lw, rs, re, rw = (points[:, lookup[j]] for j in JOINTS)
    span = .5 * (u.norm(ls-le) + u.norm(le-lw) + u.norm(rs-re) + u.norm(re-rw))
    if not np.all(np.isfinite(span) & (span > 1e-5)):
        raise ValueError("invalid arm length")

    def spine(start, end):
        return np.minimum(u.segment_distance(start, end, low, mid),
                          u.segment_distance(start, end, mid, top))

    values = {"shoulders": u.norm(ls-rs), "forearms": u.segment_distance(le, lw, re, rw),
              "wrists": u.norm(lw-rw)}
    for side, shoulder, elbow, hand in (("L", ls, le, lw), ("R", rs, re, rw)):
        # Ignore the shoulder cap, which is intentionally attached to the chest.
        values[side+"_upperarm_spine"] = spine(shoulder + .32 * (elbow-shoulder), elbow)
        values[side+"_elbow_spine"] = spine(elbow, elbow)
        values[side+"_wrist_spine"] = spine(hand, hand)
        values[side+"_forearm_spine"] = spine(elbow, hand)
    return {key: val * 100 / span for key, val in values.items()}


def alignment(rows, source):
    """Find a crop using leg rotations only, at half-frame resolution in ER time."""
    legs = a.LEGS
    game = u.unit(rows[:, legs, 4:8])
    clock = np.arange(len(rows)) / 2
    trials = []
    for shift in range(-8, 9):
        times = np.clip(clock + shift / 2, 0, len(source)-1)
        q = u.interpolate(source[:, legs], times, True)
        error = er.angle(er.qmul(er.qinv(q), game))
        trials.append((float(np.median(error)), abs(shift), shift, float(np.percentile(error, 95))))
    median, _, shift, p95 = min(trials)
    if median > 10:
        raise ValueError(f"unreliable leg match (median {median:.1f} degrees)")
    return np.clip(clock + shift / 2, 0, len(source)-1), {
        "offset_30fps": shift / 2, "median_deg": median, "p95_deg": p95}


def orientation_errors(pose, source_rot, clock, clip):
    """Source axes need a fixed rest-pose correction before comparing rotations.

    Sample hits on the actual HKX timeline. The blade axis is +Y on the Skyrim
    Weapon node, so a change of roll alone does not count as a direction error.
    """
    hits = np.clip(np.asarray(clip.times("HitFrame")) / clip.dt, 0, clip.frames-1)
    sample = np.r_[np.arange(clip.frames), hits]
    source_time = np.interp(sample, np.arange(clip.frames), clock)
    _, q = er.fk(er.S_PARENTS, u.interpolate(pose[:, :, :3], sample),
                 u.interpolate(pose[:, :, 4:8], sample, True))
    result = {}
    for bone in (u.WEAPON, SKY["L_Hand"], SKY["R_Hand"]):
        sky = er.S_NAMES[bone]
        joint = er.BODY[sky]
        src = u.interpolate(source_rot[:, er.E_IDX[joint]], source_time, True)
        expected = er.qmul(src, np.asarray(u.legacy.cal["offsets"][sky]))
        relative = u.unit(er.qmul(er.qinv(expected), q[:, bone]))
        if bone == u.WEAPON:
            axis = er.qrot(relative, np.array([0., 1., 0.]))
            angles = np.degrees(np.arccos(np.clip(axis[:, 1], -1, 1)))
            joint = "blade_direction"
        else:
            angles = er.angle(relative)
        keys = angles[:clip.frames]
        result[joint] = {"median": float(np.median(keys)), "p95": float(np.percentile(keys, 95)),
                         "max": float(keys.max()), "at_max": int(keys.argmax()),
                         "hits": angles[clip.frames:].tolist()}
    return result


def compare(action, rel, paths, joints, clips):
    key = action.source
    base = Clip(paths["active"].read_bytes())
    clock = None
    if action.category == "Battleaxe":
        import retarget_battleaxe as axe
        if action.name in axe.ACTIONS:
            move, clock, _ = axe.timeline(action.name, base)
            key = move["source"]
    blend, bevy = clips[key]
    frames = er.frames_of(key)
    ep, eq = er.er_globals(key, frames)
    if len(bevy) != frames:
        raise ValueError(f"{key}: Bevy and c0000 timelines differ")
    delta = u.norm(ep[:, [er.E_IDX[j] for j in joints]] - bevy)
    if not np.all(delta < .0001):
        raise ValueError(f"{key}: Bevy and c0000 positions differ by {delta.max():.6g} m")
    _, raw = er.retarget(key, frames, u.legacy.cal)

    def read(c):
        values = np.frombuffer(c.pose, "<f4").reshape(c.frames, c.tracks, 12).astype(float)
        if (c.tracks != len(er.S_NAMES) or c.frames < 2 or not np.isfinite(values).all()
                or not np.allclose(values[:, :, 8:11], 1, atol=1e-5)
                or not np.allclose(u.norm(values[:, :, 4:8]), 1, atol=.001)):
            raise ValueError(f"{rel}: expected full, rigid two-handed attack tracks")
        return values

    rows = read(base)
    if clock is None:
        times, match = alignment(rows, raw)
    else:
        # A piecewise clock follows the EC hit and cancel markers, including
        # charge holds. Reject obsolete greataxe templates on the same path.
        times = clock
        legs = u.interpolate(raw[:, a.LEGS], times, True)
        error = er.angle(er.qmul(er.qinv(legs), u.unit(rows[:, a.LEGS, 4:8])))
        match = {"clock": "battleaxe", "median_deg": float(np.median(error)),
                 "p95_deg": float(np.percentile(error, 95))}
        if match["p95_deg"] > .1:
            raise ValueError(f"{rel}: inconsistent retimed leg tracks {match}")
    metrics = {"ER": measures(u.interpolate(ep, times), er.E_IDX)}
    # Isolate the previous all-or-nothing shoulder adjustment before hand IK.
    # This counterfactual uses the same local translations and no smoothing.
    for label in ("raw", "clavicle"):
        local = u.interpolate(raw, times, True)
        if label == "clavicle":
            for clav, arm, _, _ in u.ARMS.values():
                fix = np.asarray(u.legacy.cal["clavicle_fix"][er.S_NAMES[clav]])
                local[:, clav] = er.qmul(local[:, clav], fix)
                local[:, arm] = er.qmul(er.qinv(fix), local[:, arm])
        metrics[label] = measures(er.fk(er.S_PARENTS, rows[:, :, :3], local)[0], SKY)
    files = {}
    for label, path in paths.items():
        data = path.read_bytes()
        c = Clip(data)
        pose = read(c)
        if (pose.shape != rows.shape or base.duration != c.duration or
                not np.array_equal(rows[:, a.LEGS], pose[:, a.LEGS])):
            raise ValueError(f"timeline or leg track changed: {path}")
        p, _ = er.fk(er.S_PARENTS, pose[:, :, :3], u.unit(pose[:, :, 4:8]))
        metrics[label] = measures(p, SKY)
        files[label] = {"path": str(path), "sha256": sha256(data).hexdigest(),
                        "calibrated_error_deg": orientation_errors(pose, eq, times, c)}
    samples = {int(np.argmin(metrics["active"][j]))
               for j in ("L_forearm_spine", "L_upperarm_spine", "forearms")}
    if action.category == "Greatsword" and action.name in ("Light1", "Light2"):
        samples.add(36 if action.name == "Light1" else 30)
    return {
        "source": key, "source_sha256": sha256(er.hkx_of(key)).hexdigest(),
        "source_frames": frames, "bevy_blend": blend, "bevy_max_delta_m": float(delta.max()),
        "relative": rel.as_posix(), "files": files, "clip_frames": base.frames,
        "alignment": match, "duration": base.duration, "hit_seconds": base.times("HitFrame"),
        "summary": {label: {name: {"min": float(x.min()), "median": float(np.median(x)),
                                   "at_min": int(x.argmin())} for name, x in row.items()}
                    for label, row in metrics.items()},
        "samples": [{"key": i, "clip_seconds": i * base.dt, "source_frame": float(times[i]),
                     **{label: {name: float(x[i]) for name, x in row.items()}
                        for label, row in metrics.items()}} for i in sorted(samples)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--class", dest="classes", action="append", choices=CLASSES)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--profile", default="STB")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    roots = sources(u.MODS.parent, args.profile)
    skeleton = winner(roots, Path("meshes/actors/character/character assets/skeleton.hkx"))
    names, parents = Pack(skeleton.read_bytes()).skeleton()
    if names[:99] != list(er.S_NAMES) or list(parents[:99]) != list(er.S_PARENTS):
        raise ValueError("profile skeleton does not match the calibration")
    groups = defaultdict(list)
    root = u.MODS/"Elden Combat"
    if root not in roots:
        raise ValueError(f"Elden Combat disabled in profile {args.profile}")
    for path in sorted((root/OAR).rglob("*.hkx")):
        rel = path.relative_to(root)
        category = a.class_prefix(rel.parts[len(OAR.parts)])
        if category in (args.classes or CLASSES) and not path.stem.endswith("Intro"):
            groups[a.identify(rel)].append(rel)
    if not groups:
        raise ValueError("no two-handed actions in the selected folder")
    archive = Path(er.SANDBOX)/"assets/player_anims.bin"
    joints, clips = baked(archive)
    report = {"profile": args.profile, "distances": "percent of average arm length (shoulder-elbow-wrist), zero-based keys",
              "bevy": str(archive), "bevy_sha256": sha256(archive.read_bytes()).hexdigest(),
              "joints": joints, "actions": {}}
    for action, variants in groups.items():
        preferred = "2HM_AttackRight" if action.name in ("Light1", "Light3") else "2HM_AttackLeft"
        supplied = [p for p in variants if args.candidate and (args.candidate/p).is_file()]
        rel = min(supplied or variants, key=lambda p: (p.stem != preferred, len(p.name), p.name))
        paths = {"active": winner(roots, rel)}
        if supplied:
            paths["candidate"] = args.candidate/rel
        item = compare(action, rel, paths, joints, clips)
        title = action.category + "/" + action.name
        report["actions"][title] = item
        print(title, item["source"], "min L forearm-spine (% arm length)",
              " ".join(f"{k}={v['L_forearm_spine']['min']:.1f}" for k, v in item["summary"].items()), flush=True)
    if args.candidate and not any("candidate" in x["files"] for x in report["actions"].values()):
        raise ValueError("no matching candidate representatives")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
