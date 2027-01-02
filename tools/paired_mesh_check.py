"""Blender regression check for paired short weapons and player mace idle."""
import argparse
from configparser import ConfigParser
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retarget_mesh_check as mesh
import retarget_pairs as pairs


def check(root, body):
    config = ConfigParser()
    config.read(root/pairs.INI, encoding="utf-8-sig")
    model = mesh.body(body)
    report = {}
    for cat in ('Mace', 'Waraxe'):
        parts = mesh.weapon_geometry(cat)
        if not parts:
            raise ValueError(f'Missing geometry for {cat}')
        geometry = [(node, parts) for node in (pairs.u.WEAPON, pairs.a.SHIELD)]
        clips = {}
        steps = config[cat.lower()].getint("Paired")
        names = {str(i): (i, pairs.CW) for i in range(1, steps+1)}
        names['run'] = (1, pairs.RUN)
        if cat == 'Mace':
            names['idle'] = (' Idle', 'dw1hm1hmidle.hkx')
        for key, (step, name) in names.items():
            path = root/pairs.OAR/f'{cat} Paired{step}'/name
            clip, x, digest = clips[key] = mesh.read(path)
            # The graph replaces the left attachment with DW_ShieldAdjustment.
            x[:, pairs.a.SHIELD, :3], x[:, pairs.a.SHIELD, 4:8] = pairs.a.shield_transform(cat, cat)
            local = mesh.interpolate(x, np.arange(2*clip.frames-1)/2)
            report[cat+key] = dict(sha256=digest, **mesh.measure(model, geometry, local))

        def transition(src, dst, start, duration):
            local = mesh.blend(clips[src], clips[dst], start, duration, 31)
            report[f'{cat} {src}-{dst} @{start:.4f}/{duration}'] = mesh.measure(model, geometry, local)

        series = ['run'] + [str(i) for i in range(1, steps+1)]
        for src, dst in zip(series, series[1:]):
            window = clips[src][0].times('AttackWinStart')[0]
            for offset in (0., .045, .09):
                transition(src, dst, window+offset, .225)
        if cat == 'Mace':
            for start in (0., 1., 2., 3., 5., 7.):
                for fade in (.12, .20):
                    transition('idle', '1', start, fade)
            for src in series:
                for fade in (.135, .225):
                    transition(src, 'idle', clips[src][0].duration-.015, fade)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=pairs.MOD)
    parser.add_argument('--body', choices=[f'{s}_{i}' for s in ('male', 'female', 'UBE') for i in (0, 1)],
                        required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    results = check(args.root, args.body)
    args.output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    count = sum(r['collisions'] for r in results.values())
    print(args.body, 'samples', sum(r['n'] for r in results.values()), 'collisions', count)
    if count:
        raise RuntimeError(f'Mesh intersections detected, see {args.output}')
