"""Convert motion_bank source tracks to an offline, pre-IK STB pose candidate."""
import argparse
from pathlib import Path
import numpy as np
from motion_bank import JOINTS, model_space, resample
import universal_retarget_stb as z

er, u = z.ER, z.u
INDEX = {name: i for i, name in enumerate(JOINTS)}


def align(a, b):
    """Shortest arc from a reference limb to an authored one, including 180 degrees."""
    a, b = u.unit(a), u.unit(b)
    if np.linalg.norm(a) < .99 or np.linalg.norm(b) < .99:
        raise ValueError("degenerate limb in reference skeleton")
    if a@b < -.999999:
        return np.r_[u.unit(np.cross(a, np.eye(3)[np.argmin(abs(a))])), 0.]
    return u.unit(np.r_[np.cross(a, b), 1.+a@b])


def convert(source):
    with np.load(source, allow_pickle=False) as data:
        rest, local, parents, indices = (data[key] for key in ("rest", "local", "parents", "indices"))
        duration, motion = float(data["duration"]), data["motion"]
    count = max(1, round(duration*60))+1
    if not (0 < duration <= 600 and count*len(rest) <= 4_000_000 and len(indices) == len(JOINTS)
            and all(-1 <= p < i for i, p in enumerate(parents))):
        raise ValueError("invalid pose source")
    model = model_space(resample(local, count), parents)[:, indices]
    bind = model_space(rest[None], parents)[0, indices]
    # Match source bind axes to the calibrated STB reference. Never infer
    # forearm roll from the three axis sets retained in the preview bank.
    reference = np.array([[*p[:3], *q[:4]] for p, q in er.E_REST])
    ref = model_space(reference[None], er.E_PARENTS)[0, [er.E_IDX[n] for n in JOINTS]]
    corrections = er.qmul(er.qinv(bind[:, 3:]), ref[:, 3:])
    for side in ("L_", "R_"):
        for start, end in (("UpperArm", "Forearm"), ("Forearm", "Hand"),
                           ("Thigh", "Calf"), ("Calf", "Foot")):
            i, j = INDEX[side+start], INDEX[side+end]
            arc = align(ref[j, :3]-ref[i, :3], bind[j, :3]-bind[i, :3])
            corrections[i] = er.qmul(er.qinv(bind[i, 3:]), er.qmul(arc, ref[i, 3:]))
    rotations = er.er_rot(er.qmul(model[:, :, 3:], corrections))
    cal = er.left_blade_fix(u.legacy.cal)[0]
    target = {er.S_IDX[name]: er.qmul(rotations[:, INDEX[er.BODY[name]]], np.asarray(offset))
              for name, offset in cal["offsets"].items()}
    # Preserve the calibrated standing height. Root trajectory stays separate.
    pelvis = (model[:, 0, :3]-bind[0, :3]+ref[0, :3]) @ er.M.T
    scale, bias = np.asarray(cal["com"]).T
    center = pelvis*scale+bias
    pos = np.tile(er.S_REF[None, :, :3], (count, 1, 1))
    rot = np.tile(er.S_REF[None, :, 4:8], (count, 1, 1))
    for name, q in cal["const"].items():
        rot[:, er.S_IDX[name]] = q
    gp, gq = np.empty_like(pos), np.empty_like(rot)
    for i, parent in enumerate(er.S_PARENTS):
        p = gp[:, parent] if parent >= 0 else np.zeros((count, 3))
        q = gq[:, parent] if parent >= 0 else np.tile([0., 0., 0., 1.], (count, 1))
        if i in target:
            rot[:, i] = er.qmul(er.qinv(q), target[i])
        if i == er.S_IDX[er.COM]:
            pos[:, i] = er.qrot(er.qinv(q), center-p)
        gp[:, i] = p+er.qrot(q, pos[:, i])
        gq[:, i] = er.qmul(q, rot[:, i])
    rot = z.skyrim_shoulders(rot)
    z.continuous_twists(rot)
    rot = u.stable_signs(u.unit(rot))
    if not np.isfinite(pos).all() or not np.isfinite(rot).all():
        raise ValueError("nonfinite target pose")
    z.check_shoulders(pos, rot)
    return dict(pos=pos, rot=rot, duration=duration, motion=motion)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    candidate = convert(args.source)
    with args.out.open("xb") as file:
        np.savez_compressed(file, **candidate)
    print("Pre-IK STB pose", candidate["pos"].shape, "shoulders OK")
