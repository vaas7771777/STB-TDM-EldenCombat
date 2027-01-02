"""Read-only, per-key arm and grip diagnostics for ground axes and 2H light greatswords.

Run with Blender Python in the STB workspace. The numeric functions only need
NumPy, so the same measurements can be used on trial poses before writing HKX.
Angles are geometric indicators, not universal physiological limits.
"""
import argparse
import csv
from pathlib import Path

import numpy as np


def dot(a, b):
    return np.sum(a*b, axis=-1)


def unit(v):
    lengths = np.linalg.norm(v, axis=-1, keepdims=True)
    if not np.all(np.isfinite(lengths) & (lengths > 1e-8)):
        raise ValueError('Missing or degenerate anatomical landmark')
    return v/lengths


def angle(a, b):
    return np.degrees(np.arccos(np.clip(dot(unit(a), unit(b)), -1., 1.)))


def projected_degrees(x):
    return np.degrees(np.arcsin(np.clip(x, -1., 1.)))


def measure(shoulder, elbow, wrist, index, middle, little, shaft, side):
    """Use knuckle bases, never animated fingertips. Positive lateral is thumbward.

    The difference between the forearm and palm angles to the same shaft
    bounds the wrist bend from below by the spherical triangle inequality.
    Turning the palm around the handle cannot reduce the bend below this value.
    """
    if side not in ('L', 'R'):
        raise ValueError(side)
    upper = unit(elbow-shoulder)
    fore = unit(wrist-elbow)
    hand = unit(middle-wrist)
    across = index-little
    radial = unit(across-hand*dot(across, hand)[..., None])
    dorsal = np.cross(hand, radial)*(1 if side == 'R' else -1)
    bend = angle(fore, hand)
    flex = angle(upper, fore)
    grip = angle(hand, shaft)
    tool = angle(fore, shaft)
    # Parallel transport the thumb-side vector from the palm to the forearm.
    # Measure it against the elbow's flexion plane, relative to thumb up.
    # A straight arm has no unique reference plane. Do not report a flip there.
    normal = np.cross(hand, fore)
    den = 1.+dot(hand, fore)
    transported = (radial+np.cross(normal, radial)
                   +np.cross(normal, np.cross(normal, radial))/np.maximum(den, 1e-8)[..., None])
    neutral = fore*dot(upper, fore)[..., None]-upper
    roll = np.degrees(np.arctan2(dot(fore, np.cross(neutral, transported)),
                                 dot(neutral, transported)))*(1 if side == 'L' else -1)
    valid = (flex >= 20.) & (flex <= 160.) & (den > 1e-6)
    return dict(elbow=flex, bend=bend, radial=projected_degrees(-dot(fore, radial)),
                dorsal=projected_degrees(-dot(fore, dorsal)),
                roll_proxy=np.where(valid, roll, np.nan),
                forearm_shaft=tool, hand_shaft=grip, bend_floor=abs(tool-grip))


def shoulder_motion(shoulder, elbow, left, right, spine, neck):
    """Separate actor-space lift from motion behind the shoulder line."""
    across = unit(right-left)
    forward = unit(np.cross(neck-spine, across))
    upper = unit(elbow-shoulder)
    return dict(upper_elevation=projected_degrees(upper[..., 2]),
                upper_back=projected_degrees(-dot(upper, forward)))


def comparison(key, poses, left):
    """Check all baked joints against c0000. Finger4 is only available in c0000."""
    import retarget_pairs as pairs
    from retarget_reference import alignment
    er, u = pairs.er, pairs.u
    names, bank = pairs.bevy()
    bevy = bank[key][1]
    gp, gq = er.er_globals(key, len(bevy))
    err = np.max(abs(gp[:, [er.E_IDX[j] for j in names]]-bevy))
    if not np.isfinite(err) or err > .0001:
        raise ValueError((key, 'Bevy joint mismatch', err))
    cal = er.left_blade_fix(u.legacy.cal)[0] if left else u.legacy.cal
    _, source = er.retarget(key, len(bevy), cal)
    clock, stats = alignment(poses, source)
    if stats['offset_30fps'] or not stats['median_deg'] <= 3. or clock[-1] != (len(poses)-1)/2:
        raise ValueError((key, 'check source timing', stats))
    return u.interpolate(gp, clock), u.interpolate(gq, clock, True), err, stats


def motions(root):
    import retarget_waraxe as axes
    from hkx_profiles import OAR
    for act, paths in axes.jobs(root):
        if act.category != 'Waraxe':
            continue
        main = min((p for p in paths if not p.stem.endswith('Intro')), key=lambda p: (len(p.name), str(p)))
        hands = ('L' if act.left else '')+('R' if act.right else '')
        yield act.category, act.name, main, act.source, hands
    for step in range(1, 6):
        name = f'Light{step}'
        path = OAR/f'DLC LightGreatsword {name}'/'2HM_AttackRight.hkx'
        yield 'LightGreatsword', name, path, axes.er.action(30, name, True)['source'], 'LR'


def sample(root, motion):
    import retarget_pairs as pairs
    import universal_retarget_stb as z
    from retarget_scan import rows
    from hkx_reader import Clip
    er, u = pairs.er, pairs.u
    kind, move, path, key, hands = motion
    shared = kind == 'LightGreatsword'
    clip = Clip((root/path).read_bytes())
    x = rows(clip)
    use_shield = not shared and 'L' in hands
    if use_shield:
        x[:, pairs.a.SHIELD, :3], x[:, pairs.a.SHIELD, 4:8] = pairs.a.shield_transform(
            kind if 'R' in hands else None, kind)
    p, q = er.fk(er.S_PARENTS, x[:, :, :3], u.unit(x[:, :, 4:8]))
    gp, gq, err, stats = comparison(key, x, use_shield)
    clavicles = u.unit(x[:, z.CLAVICLES, 4:8])
    clavicle_angle = np.degrees(u.norm(u.qlog(er.qmul(er.qinv(z.REST), clavicles))))
    centers = z.shoulder_points(x[:, :, :3], clavicles)
    landmarks = ('L_UpperArm', 'R_UpperArm', 'Spine', 'Neck')
    chest = [er.S_IDX[name] for joint in landmarks for name, target in er.BODY.items() if target == joint]
    for side in hands:
        _, sh, el, wr = u.ARMS[side]
        weapon = 'R' if shared else side
        node = u.WEAPON if weapon == 'R' else pairs.a.SHIELD
        shaft = er.qrot(q[:, node], np.array([0., 1., 0.]))
        knuckles = [er.S_IDX[f'NPC {side} Finger{i}0 [{side}F{i}0]'] for i in (1, 2, 4)]
        current = measure(*(p[:, j] for j in (sh, el, wr, *knuckles)), shaft, side)
        current.update(shoulder_motion(p[:, sh], p[:, el], *(p[:, j] for j in chest)))
        column = 'LR'.index(side)
        current.update(clavicle=clavicle_angle[:, column], shoulder_height=centers[:, column, 2],
                       shoulder_forward=centers[:, column, 1])
        # This is deviation from the Skyrim elbow hinge, not elbow flexion.
        local = er.qrot(er.qinv(q[:, sh]), unit(p[:, wr]-p[:, el]))
        current['off_hinge'] = projected_degrees(local[:, 0])
        src_names = ('UpperArm', 'Forearm', 'Hand', 'Finger1', 'Finger2', 'Finger4')
        bones = [er.E_IDX[f'{side}_{n}'] for n in src_names]
        # After the ER-to-Skyrim basis conversion the two authored axes
        # are opposite. The left supporting hand of a sword uses R_Weapon.
        forward = 1. if weapon == 'R' else -1.
        axis = er.qrot(gq[:, er.E_IDX[weapon+'_Weapon']], np.array([0., 0., forward]))
        source = measure(*(gp[:, j] for j in bones), axis, side)
        source.update(shoulder_motion(gp[:, bones[0]], gp[:, bones[1]],
                                      *(gp[:, er.E_IDX[n]] for n in landmarks)))
        for i in range(len(x)):
            row = dict(weapon=kind, move=move, side=side, key=i, seconds=round(i*clip.dt, 6),
                       source=key, bevy_max_m=float(err), leg_median_deg=round(stats['median_deg'], 5))
            for prefix, values in [('', current), ('source_', source)]:
                for name, curve in values.items():
                    value = curve[i]
                    if name == 'roll_proxy' and np.isnan(value):
                        row[prefix+name] = None
                    elif not np.isfinite(value):
                        raise ValueError((key, side, i, name, value))
                    else:
                        row[prefix+name] = round(float(value), 4)
            yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1]/'mods/Elden Combat')
    parser.add_argument('--out', type=Path, required=True, help='Per-key CSV, one row per equipped hand')
    args = parser.parse_args()
    if args.out.suffix.lower() != '.csv':
        parser.error('Output must be a CSV')
    actions = list(motions(args.root))
    if sum(m[0] == 'Waraxe' for m in actions) != 21:
        parser.error('Expected the complete STB set of 21 ground axe motions')
    results = [row for motion in actions for row in sample(args.root, motion)]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('w', newline='', encoding='utf-8-sig') as file:
        writer = csv.DictWriter(file, fieldnames=results[0])
        writer.writeheader()
        writer.writerows(results)
    print(f'{len(actions)} actions, {len(results)} hand samples written to {args.out}')


if __name__ == '__main__':
    main()
