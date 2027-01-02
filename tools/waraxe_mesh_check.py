"""Blender audit of ground waraxes, the mace sprint and the transitions between them."""
import argparse
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retarget_mesh_check as mesh
from retarget_waraxe import a, jobs, pairs, u


def weapon_shapes(metal):
    original = {cat: a.MESHES[cat] for cat in ('Waraxe', 'Mace')}
    try:
        if metal == 'iron':
            a.MESHES['Waraxe'] = (original['Waraxe'][0], 'weapons/iron/waraxe.nif')
            a.MESHES['Mace'] = ('REQUIEM - The Roleplaying Overhaul', '74_w/others/club_iron.nif')
        shapes = {cat: mesh.weapon_geometry(cat) for cat in original}
    finally:
        a.MESHES.update(original)
    if not all(shapes.values()):
        raise ValueError('Missing axe, mace or club geometry')
    return shapes


def audit(root, body, metal):
    model = mesh.body(body)
    shapes = weapon_shapes(metal)
    report, clips, weapons = {}, {}, {}

    def load(name, path, right, left):
        clip, pose, digest = mesh.read(root/path)
        if left:
            pose[:, a.SHIELD, :3], pose[:, a.SHIELD, 4:8] = a.shield_transform(right, left)
        clips[name] = clip, pose, digest
        weapons[name] = [(bone, shapes[cat]) for bone, cat in ((u.WEAPON, right), (a.SHIELD, left)) if cat]
        return clip, pose, digest

    for action, paths in jobs(root):
        name = action.category[0]+action.name
        path = min((p for p in paths if not p.stem.endswith('Intro')), key=lambda p: (len(p.name), str(p)))
        clip, pose, digest = load(name, path, action.right, action.left)
        samples = mesh.interpolate(pose, np.arange(2*clip.frames-1)*.5)
        report[name] = dict(sha256=digest, **mesh.measure(model, weapons[name], samples))

    load('M1', pairs.OAR/'Mace Paired1'/pairs.CW, 'Mace', 'Mace')
    load('MIdle', pairs.OAR/'Mace Paired Idle'/'dw1hm1hmidle.hkx', 'Mace', 'Mace')

    def transition(src, dst, start, duration):
        pose = mesh.blend(clips[src], clips[dst], start, duration, 31)
        key = f'{src} -> {dst} @{start:.4f}/{duration}'
        report[key] = mesh.measure(model, weapons[src], pose)

    chains = [['WRunLight']+[f'WLight{i}' for i in range(1, 6)],
              [f'WLeftLight{i}' for i in range(1, 6)],
              ['WPairedRun']+[f'WPairedLight{i}' for i in range(1, 5)],
              ['MPairedRun', 'M1']]
    chains.extend([first, second] for first in ('WHeavy1', 'WHeavy1Charge')
                  for second in ('WHeavy2', 'WHeavy2Charge'))
    for chain in chains:
        for src, dst in zip(chain, chain[1:]):
            start = min(clips[src][0].times('AttackWinStart', 'AttackWinStartLeft'))
            for offset in (0., .045, .09):
                transition(src, dst, start+offset, .225)
    for fade in (.135, .225):
        transition('MPairedRun', 'MIdle', clips['MPairedRun'][0].duration-.015, fade)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=pairs.MOD)
    parser.add_argument('--body', choices=[f'{s}_{i}' for s in ('male', 'female', 'UBE') for i in (0, 1)],
                        required=True)
    parser.add_argument('--metal', choices=['iron', 'steel'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    results = audit(args.root, args.body, args.metal)
    args.output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    total = sum(v['n'] for v in results.values())
    collisions = sum(v['collisions'] for v in results.values())
    print(args.body, args.metal, 'samples', total, 'collisions', collisions)
    if collisions:
        raise RuntimeError(f'Mesh intersections detected, see {args.output}')
