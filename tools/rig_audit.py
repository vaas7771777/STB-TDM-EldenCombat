"""Measure free motion separately from actual grip contact, without writing HKX."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

import numpy as np
import hkx_profiles as h
import retarget_arm_chain as fit
import universal_retarget_stb as z
from retarget_reference import baked
from rig_calibration import calibrate, frame, SPINE, SRC_SPINE
from universal_retarget_stb import ER, u, arm_components, palm_axes

qinv, qmul, qrot = ER.qinv, ER.qmul, ER.qrot


def angle(a, b):
    a, b = u.unit(a), u.unit(b)
    return np.degrees(np.arctan2(u.norm(np.cross(a, b)), (a*b).sum(-1)))


def turn(a, b):
    return np.degrees(u.norm(u.qlog(qmul(qinv(a), b))))


def visible_rig(path):
    """Measure the NIF bind landmarks separately from the Havok reference pose.

    Only local offsets are compared here. RaceMenu transforms and equipment
    scripts may still alter the live hierarchy after loading the character.
    """
    doc = u.Nif(path.read_bytes())
    nodes = {}
    for kind, block in doc.blocks:
        if kind != 'NiNode':
            continue
        name, extras = struct.unpack_from('<iI', block)
        if name < 0:
            continue
        label = doc.strings[name]
        if isinstance(label, bytes):
            label = label.decode('utf-8', errors='replace')
        # NiObjectNET name, extra-data array, controller and SSE flags.
        values = struct.unpack_from('<13f', block, 16+4*extras)
        nodes[label] = (np.array(values[:3]), values[-1])
    report = {}
    for side in 'LR':
        bones = u.ARMS[side]
        offsets = np.stack([nodes[ER.S_NAMES[j]][0] for j in bones])
        indices = calibrate().dst.knuckles[side]
        index, middle, little = [nodes[ER.S_NAMES[j]][0] for j in indices]
        palm = frame(middle, index-little)
        rest = calibrate().dst.arm_frames(side)[-1]
        report[side] = dict(max_arm_translation_delta=float(u.norm(offsets-ER.S_REF[list(bones), :3]).max()),
                            hand_scale=float(nodes[ER.S_NAMES[bones[-1]]][1]),
                            palm_axis_deg=float(angle(palm[:, 2], rest[:, 2])),
                            thumb_axis_deg=float(angle(palm[:, 1], rest[:, 1])))
    return report


def skeletons(profile):
    """Check all animated indices against both actual MO2 skeletons."""
    roots = h.sources(u.MODS.parent, profile)
    data = {}
    for sex, folder, name in [('male', 'character assets', 'skeleton'),
                              ('female', 'character assets female', 'skeleton_female')]:
        base = Path('meshes/actors/character')/folder
        hkx, nif = [h.winner(roots, base/(name+ext)) for ext in ('.hkx', '.nif')]
        names, parents, rows = ER.sky_hkx.skeleton(str(hkx))
        n = len(ER.S_NAMES)
        if list(names[:n]) != list(ER.S_NAMES) or list(parents[:n]) != list(ER.S_PARENTS):
            raise ValueError(f'Incompatible {sex} animation order or parent chain')
        rest = np.array(rows[:n])
        dpos = u.norm(rest[:, :3]-ER.S_REF[:, :3])
        drot = turn(u.unit(rest[:, 4:8]), u.unit(ER.S_REF[:, 4:8]))
        bones = sorted({j for side in 'LR' for j in u.ARMS[side]} | {42, 43, 73, 88, SPINE})
        data[sex] = dict(nodes=len(names), matched=n, hkx=sha256(hkx.read_bytes()).hexdigest(),
                         nif=sha256(nif.read_bytes()).hexdigest(), visible_rig=visible_rig(nif),
                         reference_differences={ER.S_NAMES[j]: dict(position=float(dpos[j]),
                                                degrees=float(drot[j]), scale=float(rest[j, 8]))
                                                for j in bones})
    return data


def comparison():
    c = calibrate()
    result = {}
    for side in 'LR':
        keys = c.dst.arms[side]
        trained = np.array([u.legacy.cal['offsets'][ER.S_NAMES[j]] for j in keys])
        def describe(rig):
            a, b, d, w = rig.p[list(rig.arms[side])]
            lens = rig.lengths(side)
            return dict(lengths=lens.tolist(), forearm_share=float(lens[2]/lens[1:].sum()),
                        rest_flex=float(angle(d-b, w-d)))
        result[side] = dict(source_m=describe(c.src), target_units=describe(c.dst),
                            trained_to_geometry_deg=turn(trained, c.offsets[side]).tolist())
    return result


def summarize(v):
    return {k: float(r) for k, r in zip(('median', 'p95', 'max'), np.percentile(v, [50, 95, 100]))}


def samples(pos, rotations, source):
    """All pose errors are measured in a common chest frame at native keys."""
    c = calibrate()
    gp, gq = source[:2]
    p, q = ER.fk(ER.S_PARENTS, pos, rotations)
    correct = qmul(q[:, SPINE], qinv(qmul(gq[:, SRC_SPINE], c.trunk)))
    values = {}
    for side in 'LR':
        clav, top, fore, hand = u.ARMS[side]
        _, et, ef, eh = c.src.arms[side]
        src_top = qrot(correct, gp[:, ef]-gp[:, et])
        src_fore = qrot(correct, gp[:, eh]-gp[:, ef])
        src_palm = qrot(correct, gp[:, c.src.knuckles[side][1]]-gp[:, eh])
        top_axis = p[:, fore]-p[:, top]
        fore_axis = p[:, hand]-p[:, fore]
        palm_axis = p[:, c.dst.knuckles[side][1]]-p[:, hand]
        hinge = arm_components(rotations[:, fore], rotations[:, hand], palm_axes(hand))[0]
        ref_elbow = qrot(qinv(q[:, SPINE]), u.unit(src_top))*u.norm(pos[:, fore])[:, None]
        elbow = qrot(qinv(q[:, SPINE]), top_axis)
        # Displacement of the elbow relative to the shoulder. A root turn
        # and a static difference in collar pivot must not inflate the score.
        err = elbow-ref_elbow
        native = slice(None, None, 2)
        values[side] = dict(upper_deg=angle(top_axis, src_top)[native],
                            forearm_deg=angle(fore_axis, src_fore)[native],
                            hand_deg=angle(palm_axis, src_palm)[native],
                            flex_error_deg=abs(angle(top_axis, fore_axis)-angle(src_top, src_fore))[native],
                            hinge_deg=np.degrees(np.arcsin(np.clip(abs(hinge[:, 0]), 0., 1.))),
                            elbow_travel_error=u.norm(err[4::2]-err[:-4:2]),
                            shoulder_deg=turn(rotations[:, clav], ER.S_REF[clav, 4:8]))
    return values, p, q


def grip(p, q, profile, contact):
    """Screen the left palm against the actual hilt, only during a shared grip."""
    hand, weapon = u.ARMS['L'][-1], u.WEAPON
    centre = p[:, hand]+qrot(q[:, hand], np.asarray(profile['center_in_hand']))
    local = qrot(qinv(q[:, weapon]), centre-p[:, weapon])
    axis = qrot(q[:, hand], np.asarray(profile['axis_in_hand']))
    tilt = angle(axis, qrot(q[:, weapon], np.array([0., 1., 0.])))
    # Triangle inequality on the unit sphere: even moving the entire arm
    # cannot remove this orientation mismatch at fixed weapon and palm axes.
    return dict(gap=u.norm(local[:, [0, 2]])[contact], tilt_deg=tilt[contact],
                min_turn_deg=np.maximum(0., tilt[contact]-16.))


def fixed_axis_bound(hand, shaft, held):
    """Lower bound on the worst error of *any* constant grip axis.

    Compare shaft directions in the moving palm's local frame at original
    samples. By the spherical triangle inequality a single axis cannot be
    closer than half the separation to both members of the farthest pair.
    """
    keys = np.flatnonzero(held & (np.arange(len(hand)) % 2 == 0))
    if len(keys) < 2:
        return None
    local = u.unit(qrot(qinv(hand[keys]), shaft[keys]))
    dots = local@local.T
    i, j = np.unravel_index(np.argmin(dots), dots.shape)
    span = float(angle(local[i], local[j]))
    return dict(keys=[int(keys[i]), int(keys[j])], span_deg=span, lower_bound_deg=span*.5)


def locked_error(pos, before, after):
    """Track both full weapon orientation and origin, including non-strike keys."""
    keep = set(range(len(ER.S_NAMES)))-set(u.ARMS['L'])-{
        j for j in z.TWIST if 'NPC L ' in ER.S_NAMES[j]}
    if not np.array_equal(before[:, sorted(keep)], after[:, sorted(keep)]):
        raise ValueError('Fixed weapon pass edited a non-support track')
    t = np.arange(4*len(pos)-3)*.25
    points = u.interpolate(pos, t)
    def blade(rot):
        p, q = ER.fk(ER.S_PARENTS, points, u.interpolate(rot, t, True))
        return p[:, u.WEAPON], q[:, u.WEAPON]
    pa, qa = blade(before)
    pb, qb = blade(after)
    if not np.array_equal(pa, pb) or not np.array_equal(qa, qb):
        raise ValueError('Changed weapon path')
    return len(t)


def travel_check(row):
    """Detect a worse peak error than the input on short elbow movements."""
    paths = row['left_arm']
    ref = np.asarray(paths['bounded']['elbow_delta_4keys'])
    result = {}
    for stage in ('template', 'fitted'):
        delta = np.asarray(paths[stage]['elbow_delta_4keys'])
        error = u.norm(delta-ref)
        i = int(np.argmax(error))
        result[stage] = dict(max_error=float(error[i]), start=i,
                             actual=delta[i].tolist(), expected=ref[i].tolist())
    result['regressed'] = result['fitted']['max_error'] > result['template']['max_error']+.001
    return result


def rejected(actions):
    """A successful contact fit alone is insufficient to approve a motion."""
    return [k for k, row in actions.items()
            if row['arm_check'] != 'pass' or row['travel_check']['regressed']]


def audit(root, selected=None, solve=False):
    records, aggregate = {}, {}
    c = calibrate()
    groups = fit.inventory(root)
    if selected and set(selected)-groups.keys():
        raise ValueError('Unknown action')
    profile = json.loads(z.PROFILES.read_text())['Greatsword']
    oriented, axes = baked(Path(ER.SANDBOX)/'assets/player_anims.bin', orientations=True)
    if not {'Head', 'L_Weapon', 'R_Weapon'}.issubset(oriented):
        raise ValueError('Missing Bevy orientation channels')
    bones = [ER.E_IDX[j] for j in oriented]
    for name in selected or groups:
        key, hands, paths = groups[name]
        clip, x = fit.read(root, paths, name.startswith('W') and 'L' in hands)
        source = fit.reference(name, key, x, False)
        expected = qrot(source[1][::2, bones, None], ER.M.T)
        actual = axes[key][1][:len(expected)]
        if actual.shape != expected.shape:
            raise ValueError((key, 'different Bevy orientation clock'))
        axis_error = float(np.max(angle(expected, actual)))
        if not np.isfinite(axis_error) or axis_error > .001:
            raise ValueError((key, 'different Bevy axes', axis_error))
        pos, raw = x[:, :, :3], u.unit(x[:, :, 4:8])
        row = dict(keys=len(x), source=key, alignment=source[-1], stages={})
        row['alignment']['bevy_axes_max_deg'] = axis_error
        held = fit.contact_curve(*source[:2]) > .99 if name.startswith('G') else None
        stages = dict(template=raw, trained=source[2])
        for mode in ('axis', 'neutral', 'bounded'):
            stages[mode] = c.local(pos, raw, source, shoulder=mode, stride=2)
        z.check_shoulders(pos, stages['bounded'])
        _, q0 = ER.fk(ER.S_PARENTS, pos, raw)
        try:
            z.check_shoulders(pos, raw)
            row['template_shoulders'] = 'pass'
        except ValueError as exc:
            row['template_shoulders'] = str(exc)
        if solve:
            target = fit.targets(name, hands, x, clip, fit.canonical(paths), source, rig=c)
            stages['fitted'] = z.solve_arm_chain(pos, raw.copy(), target, fit.make_solver)
            if target['fixed_weapon']:
                row['locked_samples'] = locked_error(pos, raw, stages['fitted'])
            try:
                z.check_arm_chain(pos, stages['fitted'], profile=target['profile'], contact=target.get('contact'))
                row['arm_check'] = 'pass'
            except ValueError as exc:
                row['arm_check'] = str(exc)
        for stage, rot in stages.items():
            data, p, q = samples(pos, rot, source)
            metrics = {k: np.concatenate([data[side][k] for side in 'LR']) for k in data['L']}
            left = z.arm_path(pos, rot, 'L')
            row.setdefault('left_arm', {})[stage] = dict(
                peak_hinge_deg=float(data['L']['hinge_deg'].max()),
                peak_clavicle_deg=float(data['L']['shoulder_deg'].max()),
                elbow_delta_4keys=(left[4:, 1]-left[:-4, 1]).round(4).tolist(),
                flex_deg=angle(left[:, 1]-left[:, 0], left[:, 2]-left[:, 1]).round(4).tolist())
            if held is not None and held.any():
                metrics.update(grip(p, q, profile, held))
                metrics['blade_change_deg'] = turn(q[:, u.WEAPON], q0[:, u.WEAPON])
                if stage == 'bounded':
                    # Check the free left hand against the unmodified Skyrim
                    # hilt, separately from the free two-arm reconstruction.
                    left = raw.copy()
                    left[:, u.ARMS['L']] = rot[:, u.ARMS['L']]
                    lp, lq = ER.fk(ER.S_PARENTS, pos, left)
                    frozen = grip(lp, lq, profile, held)
                    row['fixed_weapon'] = {k: summarize(v) for k, v in frozen.items()}
                    row['held_keys'] = np.flatnonzero(held).tolist()
                    row['min_turn_by_held_key'] = frozen['min_turn_deg'].round(4).tolist()
                    src_q = source[1]
                    row['constant_grip'] = {
                        'source': fixed_axis_bound(src_q[:, ER.E_IDX['L_Hand']],
                            qrot(src_q[:, ER.E_IDX['R_Weapon']], np.array([0., 0., 1.])), held),
                        'target': fixed_axis_bound(lq[:, u.ARMS['L'][-1]],
                            qrot(lq[:, u.WEAPON], np.array([0., 1., 0.])), held)}
            if not all(v.size and np.isfinite(v).all() for v in metrics.values()):
                raise ValueError((name, stage, 'missing or non-finite result'))
            row['stages'][stage] = {k: summarize(v) for k, v in metrics.items()}
            for k, values in metrics.items():
                aggregate.setdefault(stage, {}).setdefault(k, []).append(values)
        if solve:
            row['travel_check'] = travel_check(row)
        records[name] = row
    summary = {k: {m: summarize(np.concatenate(v)) for m, v in stats.items()} for k, stats in aggregate.items()}
    return dict(actions=records, totals=summary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1]/'mods/Elden Combat')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--profile', default='STB')
    parser.add_argument('--only', nargs='+')
    parser.add_argument('--fit', action='store_true', help='Also evaluate whole-clip grip fitting in memory')
    parser.add_argument('--strict', action='store_true', help='Run --fit and exit 2 on joint or movement failure')
    args = parser.parse_args()
    if args.strict:
        args.fit = True
    report = dict(skeletons=skeletons(args.profile), calibration=comparison(),
                  **audit(args.root, args.only, args.fit))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    print(len(report['actions']), 'actions')
    for label, totals in report['totals'].items():
        print(label, 'p95', {k: round(v['p95'], 4) for k, v in totals.items()})
    if args.fit:
        failed = rejected(report['actions'])
        print('Joint or elbow travel failures:', failed)
        print('Diagnostic run only. No HKX files written.')
        if args.strict and failed:
            raise SystemExit(2)
