"""Blender BVH regression check for the paired and two-hand arm-chain pass."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import numpy as np
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hkx_profiles as h
import retarget_arm_chain as fit
import retarget_mesh_check as mesh
from universal_retarget_stb import ER, a, u, rotation_mix, smoothstep


def geometry(roots, category, metal):
    if category == 'Greatsword':
        mesh.models(category)
    key = 'IronClaymore' if category == 'Greatsword' and metal == 'iron' else category
    leaf = 'weapons/iron/waraxe.nif' if key == 'Waraxe' and metal == 'iron' else a.MESHES[key][1]
    file = h.winner(roots, Path('meshes')/leaf)
    a.MESHES[key] = (file.relative_to(u.MODS).parts[0], leaf)
    shapes = mesh.weapon_geometry(key)
    if not shapes:
        raise ValueError(f'No collision geometry for {file}')
    return shapes


def regions(body):
    parts = body.regions.copy()
    weights = np.zeros((len(body.vertices), 99))
    for joint, ids, _, influence in body.groups:
        weights[ids, joint] = influence[:, 0]
    for side, (_, upper, fore, hand) in u.ARMS.items():
        twist = range(52, 56) if side == 'L' else range(56, 60)
        fingers = [i for i, name in enumerate(ER.S_NAMES) if f'NPC {side} Finger' in name]
        parts[side+'Arm'] = body.region(weights[:, [upper, fore, *twist]].sum(1) > .55)
        # Exclude vertices shared by the hand and the sleeve at the wrist.
        parts[side+'Palm'] = body.region(weights[:, [hand, *fingers]].sum(1) > .90)
    return parts


def tree(vertices, triangles):
    return BVHTree.FromPolygons(vertices.tolist(), triangles, all_triangles=True)


def overlaps(body, parts, weapons, shared, nodes, p, q):
    points = body.deform(p, q)
    trees = {key: tree(points[ix], faces) for key, (ix, faces) in parts.items()}
    hits = Counter()
    for left, right in [('L', 'body'), ('R', 'body'), ('L', 'R'),
                        ('LPalm', 'LArm'), ('RPalm', 'RArm')]:
        count = len(trees[left].overlap(trees[right]))
        if count:
            hits[left+'_'+right] += count
    held = []
    for node in nodes:
        for vertices, faces, _ in weapons:
            weapon = tree(p[node]+ER.qrot(q[node], vertices), faces)
            held.append((node, weapon))
            for part in ('body', 'LArm', 'RArm', 'LPalm', 'RPalm'):
                pairs = weapon.overlap(trees[part])
                if not pairs:
                    continue
                # A clenched palm touches its own hilt. Test any blade beyond
                # the guard, plus the full other weapon on separate grips.
                if part.endswith('Palm') and (shared or part[0] == ('L' if node == 42 else 'R')):
                    polygons = np.asarray(faces)[np.asarray(pairs)[:, 0]]
                    count = np.count_nonzero(vertices[polygons, 1].mean(1) > (16 if shared else 12))
                else:
                    count = len(pairs)
                if count:
                    hits[f'{node}_{part}'] += int(count)
    count = sum(len(x.overlap(y)) for node, x in held for other, y in held if node < other)
    if count:
        hits['weapons'] += count
    return hits


def transitions(clips, roots):
    # Shared axe/mace idle in the current graph. The attack-only snapshot
    # intentionally excludes it. Read the actual third-person winner.
    idle = h.winner(roots, h.OAR/'Mace Paired Idle/dw1hm1hmidle.hkx')
    c, x, _ = mesh.read(idle)
    x[:, a.SHIELD, :3], x[:, a.SHIELD, 4:8] = a.shield_transform('Waraxe', 'Waraxe')
    clips['Idle'] = c, x
    for family, count in [('WPairedLight', 4), ('WLight', 5), ('WLeftLight', 5), ('GLight', 5)]:
        paired = family == 'WPairedLight'
        for i in range(0 if paired else 1, count):
            first = family+str(i) if i else 'Idle'
            second = family+str(i+1)
            outgoing, a0 = clips[first]
            incoming, b0 = clips[second]
            start = min(outgoing.times('AttackWinStart', 'AttackWinStartLeft')) if i else .505
            seconds = .208 if paired else .267
            if family == 'GLight':
                seconds = .2 if i == 1 else 1/6
            if not i:
                seconds = .203
            t = np.linspace(0., seconds, 1+round(seconds*240))
            rate = .967 if paired else 1.
            p, q = mesh.interpolate(a0, (start+t*(rate if i else 1.))/outgoing.dt)
            r, s = mesh.interpolate(b0, t*rate/incoming.dt)
            for curve in ('linear', 'smooth'):
                w = t/seconds
                if curve == 'smooth':
                    w = smoothstep(w)
                blend = p+(r-p)*w[:, None, None], rotation_mix(q, s, w[:, None])
                yield first+'-'+second+'-'+curve, second, t, blend


def run(args):
    groups = fit.inventory(args.root)
    if len(groups) != 47:
        raise ValueError('Expected the complete axe and light greatsword set')
    roots = h.sources(u.MODS.parent, args.profile)
    body = mesh.body(args.body)
    parts = regions(body)
    weapons = {k: geometry(roots, k, args.metal) for k in ('Waraxe', 'Greatsword')}
    report, clips = {}, {}

    def check(label, name, times, pose):
        shared = name.startswith('G')
        if args.family != 'all' and args.family != ('sword' if shared else 'axes'):
            return
        category = 'Greatsword' if shared else 'Waraxe'
        nodes = [u.WEAPON] if shared else [a.SHIELD if s == 'L' else u.WEAPON for s in groups[name][1]]
        contacts = []
        p, q = ER.fk(ER.S_PARENTS, *pose)
        for t, pos, rot in zip(times, p, q):
            hits = overlaps(body, parts, weapons[category], shared, nodes, pos, rot)
            if hits:
                contacts.append((float(t), dict(hits)))
        report[label] = dict(samples=len(times), contacts=contacts)
        if contacts:
            print(label, len(contacts), 'intersections, first', contacts[0], flush=True)

    for name, (_, hands, paths) in groups.items():
        c, x = clips[name] = fit.read(args.root, paths, name.startswith('W') and 'L' in hands)
        frames = np.arange(2*c.frames-1)*.5
        check(name, name, frames*c.dt, mesh.interpolate(x, frames))
    for sample in transitions(clips, roots):
        check(*sample)
    args.output.write_text(json.dumps(report, indent=2))
    hits = sum(len(r['contacts']) for r in report.values())
    print(args.body, args.metal, len(report), 'sequences', sum(r['samples'] for r in report.values()),
          'poses', hits, 'intersecting', flush=True)
    if hits:
        raise RuntimeError(f'Check {args.output}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--profile', default='STB Pandora')
    parser.add_argument('--family', choices=('all', 'axes', 'sword'), default='all')
    parser.add_argument('--body', choices=[f'{s}_{i}' for s in ('male', 'female', 'UBE') for i in (0, 1)],
                        required=True)
    parser.add_argument('--metal', choices=['iron', 'steel'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args(sys.argv[sys.argv.index('--')+1:]))
