"""Skinned mesh and combo transition checks for the STB two-handed retargeter (Blender)."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_retarget_stb import EC, ER, a, u, groups, Clip
from retarget_mesh_audit import Mesh
from elden_retarget_audit import overlaps, weapon_geometry
from bsa_tool import BSA


def body(label):
    sex, weight = label.rsplit('_', 1)
    if sex == 'UBE':
        return Mesh(u.MODS.parent/f'overwrite/Meshes/!UBE/preview_{weight}.nif')
    archive = BSA(u.ROOT/'Data/Skyrim - Meshes0.bsa')
    lookup = {str(Path(rec[0]).as_posix()).lower(): rec for rec in archive.files}
    base = 'meshes/actors/character/character assets/'
    parts = [base+f'{sex}{part}_{weight}.nif' for part in ('body', 'hands', 'feet')]
    parts.append(base+sex+'head.nif')
    with open(archive.path, 'rb') as f:
        return Mesh([archive.read(f, lookup[key]) for key in parts])


def models(category):
    if category == 'Greatsword':
        a.MESHES['IronClaymore'] = (a.MESHES[category][0], 'weapons/iron/IronClaymore.nif')
        return ['IronClaymore', category]
    if category == 'Kw Colossalsword':
        a.MESHES[category] = ('STB', 'ultra greatswords/iron/claymore.nif')
    return [category]


def read(path):
    raw = path.read_bytes()
    c = Clip(raw)
    if c.tracks != 99 or not c.dt:
        raise ValueError(f'Need a full-body clip: {path}')
    x = np.frombuffer(c.pose, '<f4').reshape(c.frames, c.tracks, 12).astype(float)
    if not np.allclose(x[:, :, 8:11], 1, atol=.0001):
        raise ValueError(f'Need rigid transforms: {path}')
    return c, x, sha256(raw).hexdigest()


def interpolate(x, frames):
    keys = np.clip(frames, 0, len(x)-1)
    return u.interpolate(x[:, :, :3], keys), u.interpolate(x[:, :, 4:8], keys, True)


def blend(first, second, start, duration, count, *, outgoing=1., incoming=1.):
    seconds = np.linspace(0, duration, count)
    a_pos, a_rot = interpolate(first[1], (seconds*outgoing+start)/first[0].dt)
    b_pos, b_rot = interpolate(second[1], seconds*incoming/second[0].dt)
    t = (seconds/duration)[:, None, None]
    b_rot *= np.where((a_rot*b_rot).sum(-1, keepdims=True) < 0, -1., 1.)
    return (1-t)*a_pos+t*b_pos, u.unit((1-t)*a_rot+t*b_rot)


def measure(mesh, geometry, local):
    p, q = ER.fk(ER.S_PARENTS, *local)
    hits = [overlaps(mesh, ip, iq, geometry) for ip, iq in zip(p, q)]
    return dict(n=len(hits), collisions=sum(any(h.values()) for h in hits),
                hits={k: [i for i, h in enumerate(hits) if h.get(k)] for k in sorted(set().union(*hits))},
                peak={k: max(h.get(k, 0) for h in hits) for k in sorted(set().union(*hits))})


def run(args):
    mesh = body(args.body)
    geometry = [(u.WEAPON, weapon_geometry(model)) for model in models(args.category)]
    if not all(parts for _, parts in geometry):
        raise ValueError('Missing weapon geometry')
    report = {}
    loaded = {}
    for action, paths in groups(args.category).items():
        if args.action and action.name not in args.action:
            continue
        preferred = '2HM_AttackRight' if action.name in ('Light1', 'Light3') else '2HM_AttackLeft'
        if args.category == 'Battleaxe':
            preferred = preferred.replace('2HM_', '2HW_')
        rel = min((p for p in paths if not p.stem.endswith('Intro')),
                  key=lambda p: (p.stem != preferred, len(p.name), p.name))
        clip, x, digest = loaded[action.name] = read(args.root/rel)
        indices = np.arange(2*clip.frames-1)*.5
        result = measure(mesh, geometry, interpolate(x, indices))
        report[action.name] = dict(path=rel.as_posix(), sha256=digest, **result)
        print(args.body, action.name, result['n'], result['collisions'], flush=True)
    if args.category in ('Greatsword', 'Battleaxe'):
        # Replay the measured slow-motion transition and sample the same range
        # of offsets from the combo window on the other steps.
        chains = [('Light1', 'Light2'), ('Light2', 'Light3'), ('Light3', 'Light4'),
                  ('Heavy1', 'Heavy2'), ('Heavy1Charge', 'Heavy2Charge')]
        if args.category == 'Battleaxe':
            chains.extend((src, dst) for src in loaded for dst in loaded
                          if (src.startswith('Light') and dst in ('Heavy1', 'Heavy1Charge'))
                          or (src.startswith(('Heavy', 'Run')) and dst == 'Light1'))
            chains.extend([('Heavy1', 'Heavy2Charge'), ('Heavy1Charge', 'Heavy2')])
        for first, second in chains:
            if first not in loaded or second not in loaded:
                continue
            begin = min(loaded[first][0].times('AttackWinStart', 'AttackWinStartLeft'))
            for offset in (0., .045, .09):
                start = begin+offset
                local = blend(loaded[first], loaded[second], start, .225, 31)
                report[f'{first}-{second}@{start:.3f}'] = measure(mesh, geometry, local)
    if not report or set(args.action or ()) - report.keys():
        raise ValueError('Unknown action in requested class')
    args.output.write_text(json.dumps(report, indent=2))
    count = sum(item['collisions'] for item in report.values())
    print('Total', sum(item['n'] for item in report.values()), 'overlap', count, flush=True)
    if count:
        raise RuntimeError(f'{count} sampled poses have mesh intersections, see {args.output}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=EC)
    parser.add_argument('--class', dest='category', default='Greatsword')
    parser.add_argument('--action', nargs='+')
    parser.add_argument('--body', choices=[f'{s}_{i}' for s in ['male', 'female', 'UBE'] for i in (0, 1)], required=True)
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args(sys.argv[sys.argv.index('--')+1:]))
