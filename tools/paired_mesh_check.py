"""Blender regression check for paired short weapons and the shared player stance."""
import argparse
from configparser import ConfigParser
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retarget_mesh_check as mesh
import retarget_pairs as pairs
from waraxe_mesh_check import weapon_shapes

# Additional handoffs from the player trace. Rates and fade lengths are
# approximations. The second axe input was held well past the combo gate.
HANDOFFS = {
    'Waraxe': (.967, [('idle', '1', .505, .203), ('1', '2', 1.192, .208),
                      ('2', '3', 1.649, .208), ('3', '4', .920, .208), ('4', 'idle', 2.228, .209)]),
    'Mace': (.969, [('idle', '1', .191, .204), ('1', '2', 1.091, .208),
                    ('2', '3', 1.027, .208), ('3', 'idle', 1.890, .209)]),
}


def arm_sections(model):
    """Select material points in overlapping bands along the bind-pose humeri."""
    u = pairs.u
    groups = {}
    for side, helpers in (('L', (54, 55)), ('R', (58, 59))):
        _, shoulder, elbow, _ = u.ARMS[side]
        weight = np.zeros(len(model.vertices))
        for bone, indices, _, values in model.groups:
            if bone in (shoulder, *helpers):
                weight[indices] += values[:, 0]
        offset = model.vertices-u.REF_POS[shoulder]
        axis = u.REF_POS[elbow]-u.REF_POS[shoulder]
        along = (offset@axis)/(axis@axis)
        radius = u.norm(offset-along[:, None]*axis)
        rings = []
        for center in np.arange(.15, .86, .10):
            ids = np.flatnonzero((weight > .38) & (abs(along-center) < .10) & (radius > 1.3))
            if len(ids):
                rings.append((ids, radius[ids]))
        if not rings:
            raise ValueError(f'No weighted upper arm on {side}')
        groups[side] = (shoulder, elbow, rings)
    return groups


def arm_radius(model, groups, local):
    """Smallest mean radius relative to bind, including interpolated half-keys."""
    p, q = mesh.ER.fk(mesh.ER.S_PARENTS, *local)
    result = {side: float('inf') for side in groups}
    for pos, rot in zip(p, q):
        vertices = model.deform(pos, rot)
        for side, (shoulder, elbow, rings) in groups.items():
            axis = pairs.u.unit(pos[elbow]-pos[shoulder])
            for ids, rest in rings:
                offset = vertices[ids]-pos[shoulder]
                distance = pairs.u.norm(offset-(offset@axis)[:, None]*axis)
                ratio = float(np.mean(distance/rest))
                if not np.isfinite(ratio):
                    raise ValueError('Invalid skinned arm')
                result[side] = min(result[side], ratio)
    return result


def check(root, body, metal='steel'):
    config = ConfigParser()
    config.read(root/pairs.INI, encoding="utf-8-sig")
    model = mesh.body(body)
    shapes = weapon_shapes(metal)
    sections = arm_sections(model)
    report = {}
    for cat in ('Mace', 'Waraxe'):
        geometry = [(node, shapes[cat]) for node in (pairs.u.WEAPON, pairs.a.SHIELD)]
        clips = {}
        steps = config[cat.lower()].getint("Paired")
        paths = {str(i): f'{cat} Paired{i}/{pairs.CW}' for i in range(1, steps+1)}
        paths['run'] = f'{cat} Paired1/{pairs.RUN}'
        paths['idle'] = 'Mace Paired Idle/dw1hm1hmidle.hkx'
        for key, rel in paths.items():
            path = root/pairs.OAR/rel
            clip, x, digest = clips[key] = mesh.read(path)
            # The graph replaces the left attachment with DW_ShieldAdjustment.
            x[:, pairs.a.SHIELD, :3], x[:, pairs.a.SHIELD, 4:8] = pairs.a.shield_transform(cat, cat)
            local = mesh.interpolate(x, np.arange(2*clip.frames-1)/2)
            report[cat+key] = dict(sha256=digest, **mesh.measure(model, geometry, local))
            if cat == 'Waraxe' and key != 'idle':
                report[cat+key]['arm_radius'] = arm_radius(model, sections, local)

        def transition(src, dst, start, duration, rate=1.):
            local = mesh.blend(clips[src], clips[dst], start, duration, 31,
                               outgoing=1. if src == 'idle' else rate, incoming=1. if dst == 'idle' else rate)
            report[f'{cat} {src}-{dst} @{start:.4f}/{duration}'] = mesh.measure(model, geometry, local)

        series = ['run'] + [str(i) for i in range(1, steps+1)]
        for src, dst in [*zip(series, series[1:]), ('run', '2')]:
            window = clips[src][0].times('AttackWinStart')[0]
            for offset in (0., .045, .09):
                transition(src, dst, window+offset, .225)
        for start in (0., 1., 2., 3., 5., 7.):
            for fade in (.12, .20):
                transition('idle', '1', start, fade)
        for src in series:
            for fade in (.135, .225):
                transition(src, 'idle', clips[src][0].duration-.015, fade)
        rate, handoffs = HANDOFFS[cat]
        for src, dst, start, duration in handoffs:
            transition(src, dst, start, duration, rate)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=pairs.MOD)
    parser.add_argument('--body', choices=[f'{s}_{i}' for s in ('male', 'female', 'UBE') for i in (0, 1)],
                        required=True)
    parser.add_argument('--metal', choices=['iron', 'steel'], default='steel')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    results = check(args.root, args.body, args.metal)
    args.output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    count = sum(r['collisions'] for r in results.values())
    print(args.body, args.metal, 'samples', sum(r['n'] for r in results.values()), 'collisions', count)
    # A contracted arm can have zero intersections precisely because it
    # collapsed. These floors are specific to the tested NIF families.
    floor = .75 if args.body.startswith('male_') else .50
    for name, result in results.items():
        for side, ratio in result.get('arm_radius', {}).items():
            if ratio < floor:
                raise RuntimeError(f'{name} {side} arm radius {ratio:.2f} below {floor}, see {args.output}')
    if count:
        raise RuntimeError(f'Mesh intersections detected, see {args.output}')
