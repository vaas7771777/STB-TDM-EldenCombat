"""Audit active arm trajectories in the merged EC pack. Run with Blender's Python."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

from hkx_reader import Clip, files
from hkx_profiles import ANIM, sources, winner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
import universal_retarget as u

ER = u.ER
ARM = [i for side in 'LR' for i in u.ARMS[side]]
TWIST = [i for i, name in enumerate(ER.S_NAMES) if 'Twist' in name]
CHEST = [u.IDX[name] for name in ('NPC Spine [Spn0]', 'NPC Spine1 [Spn1]', 'NPC Spine2 [Spn2]')]


def rows(clip):
    if clip.tracks not in (97, 99):
        raise ValueError(f'Unsupported track count {clip.tracks}')
    values = np.frombuffer(clip.pose, '<f4').reshape(clip.frames, clip.tracks, 12)
    full = np.repeat(ER.S_REF[None], clip.frames, axis=0).astype(float)
    full[:, :clip.tracks] = values
    if not np.isfinite(full).all() or not np.allclose(u.norm(full[:, :, 4:8]), 1, atol=.001):
        raise ValueError('Invalid pose')
    # Havok QsTransform composes child translations with inherited scale.
    # Carry it into the offsets before using the rigid FK evaluator.
    scales = full[:, :, 8:11].copy()
    if not np.allclose(scales, 1, atol=.00001):
        for i, parent in enumerate(ER.S_PARENTS):
            if parent >= 0:
                full[:, i, :3] *= scales[:, parent]
                scales[:, i] *= scales[:, parent]
    return full


def bend_report(q, bones):
    if len(q) < 2:
        return {}
    local = q[:, bones]
    velocity = u.qlog(ER.qmul(ER.qinv(local[:-1]), local[1:]))
    result = {}
    for name, vec in (('step', velocity), ('change', np.diff(velocity, axis=0))):
        if len(vec):
            degrees = np.degrees(u.norm(vec))
            i, j = np.unravel_index(degrees.argmax(), degrees.shape)
            result[name] = [round(float(degrees[i, j]), 3), int(i+1), ER.S_NAMES[bones[j]]]
    return result


def measure(batch, body):
    # Batch different clips for vectorized FK only. Never take differences across a seam.
    x = np.concatenate([rows(clip) for clip, _ in batch])
    pos, rot = x[:, :, :3], u.unit(x[:, :, 4:8])
    solver = u.RetargetSolver(pos, rot, rot, u.Grip((-20, 20), ()), np.zeros(len(x)),
                              np.zeros((len(x), 3)), body)
    ids = np.arange(len(x))
    p, q = solver.fk(ids, np.zeros((len(x), 1, len(solver.joints), 3)))
    segments = solver.segments(ids, p, q)
    clear = solver.clearance(p, q, *segments)[:, 0]
    arms = solver.limb_clearance(*segments)[:, 0].min(axis=1)
    start = 0
    for clip, entry in batch:
        span = slice(start, start+clip.frames)
        for side, part in zip('LR', np.split(clear[span], 2, axis=1)):
            frame, bone, shape = np.unravel_index(part.argmin(), part.shape)
            entry[side] = dict(min=round(float(part.min()), 3), frame=int(frame), segment=int(bone),
                               body=body[shape].name, deep=int((part.min(axis=(1, 2)) < -2).sum()))
        entry['arms'] = dict(min=round(float(arms[span].min()), 3), frame=int(arms[span].argmin()),
                             deep=int((arms[span] < -2).sum()))
        for key, bones in (('joints', ARM), ('twists', TWIST), ('spine', CHEST)):
            entry[key] = bend_report(rot[span], bones)
        start += clip.frames


def scan(output):
    roots = sources(u.MODS.parent, 'STB')
    ec = u.MODS/'Elden Combat'
    if ec not in roots:
        raise ValueError('Elden Combat is disabled')
    active = [p for p in roots[:roots.index(ec)+1] if (p/ANIM).is_dir()]
    body = u.ube_body()
    groups, batch, n = {}, [], 0
    for path in files(ec/ANIM):
        rel = path.relative_to(ec)
        source = winner(active, rel)
        raw = source.read_bytes()
        clip = Clip(raw)
        if clip.pose_id not in groups:
            entry = dict(frames=clip.frames, paths=[])
            groups[clip.pose_id] = entry
            batch.append((clip, entry))
            n += clip.frames
        groups[clip.pose_id]['paths'].append(dict(path=rel.as_posix(), mod=source.parents[len(rel.parts)-1].name,
                                                  sha256=hashlib.sha256(raw).hexdigest(), dt=clip.dt))
        if n >= 600:
            measure(batch, body)
            batch, n = [], 0
    if batch:
        measure(batch, body)
    output.write_text(json.dumps(groups, ensure_ascii=False), encoding='utf-8')
    print(len(groups), 'unique pose sequences,', sum(len(g['paths']) for g in groups.values()), 'paths')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    scan(parser.parse_args().output)
