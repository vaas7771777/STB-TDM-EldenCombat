"""Bounded IK adjustments around measured contacts. Run inside Blender after retarget_mesh_check."""
import argparse
from itertools import product
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retarget_mesh_check import body, models, weapon_geometry, read, interpolate, measure
from universal_retarget_stb import ARM, EDIT, ER, EC, PROFILES, a, u, write, continuous_twists, bend_report, TWIST, approach
from universal_retarget_stb import smooth_fit, check_shoulders


def taper(keys, left, right, width=12):
    distance = np.maximum(0., np.maximum(left-keys, keys-right))
    t = np.clip(1-distance/width, 0, 1)
    return t**3*(10+t*(-15+6*t))


def adjust(x, region, turn, weights):
    """Steer a clavicle and compensate at the elbow, preserving both hand transforms.

    For weapon contacts, rotate both arms around the centre of the collarbones.
    The two clavicles have different origins, so solve each wrist again.
    """
    pos = x[:, :, :3]
    rot = u.unit(x[:, :, 4:8])
    p, q = ER.fk(ER.S_PARENTS, pos, rot)
    shift = u.qexp(np.radians(weights[:, None]*np.asarray(turn)))
    chest = q[:, u.IDX['NPC Spine2 [Spn2]']]
    global_turn = ER.qmul(ER.qmul(chest, shift), ER.qinv(chest))
    pivot = .5*(p[:, u.ARMS['L'][0]]+p[:, u.ARMS['R'][0]])
    for side in ('LR' if region == 'weapon_body' else 'L' if region == 'left_body' else 'R'):
        clav, upper, fore, hand = u.ARMS[side]
        rot[:, clav] = ER.qmul(shift, rot[:, clav])
        goal, desired = p[:, hand], q[:, hand]
        if region == 'weapon_body':
            goal = pivot+ER.qrot(global_turn, goal-pivot)
            desired = ER.qmul(global_turn, desired)
        else:
            rot[:, upper] = ER.qmul(ER.qinv(ER.qmul(chest, rot[:, clav])), q[:, upper])
        u.legacy.solve_arm(side, goal, pos, rot)
        gp, gq = ER.fk(ER.S_PARENTS, pos, rot)
        if u.norm(gp[:, hand]-goal).max() > .06:
            return None
        rot[:, hand] = ER.qmul(ER.qinv(gq[:, fore]), desired)
    continuous_twists(rot)
    y = x.copy()
    y[:, EDIT, 4:8] = u.stable_signs(u.unit(rot))[:, EDIT]
    return y


def bridge(x, flight, profile, length=16):
    """Preserve the authored landing timing and join the full air end pose."""
    y = x.copy()
    q = u.unit(y[:, EDIT, 4:8])
    end = u.unit(flight[-1, EDIT, 4:8])
    correction = u.qlog(ER.qmul(end, ER.qinv(q[0])))
    weight = taper(np.arange(len(x)), 0, 0, length)
    y[:, EDIT, 4:8] = u.stable_signs(ER.qmul(u.qexp(weight[:, None, None]*correction), q))
    y[0, EDIT, 4:8] = end
    # Interpolation can rotate the palm away from the handle even with clean
    # endpoints. Recover the grip axis first, then correct the transverse offset.
    pos = y[:, :, :3]
    rot = u.unit(y[:, :, 4:8])
    p, world = ER.fk(ER.S_PARENTS, pos, rot)
    hand = u.ARMS['L'][-1]
    axis = ER.qrot(world[:, hand], np.asarray(profile['axis_in_hand']))
    shaft = ER.qrot(world[:, u.WEAPON], np.array([0., 1., 0.]))
    if np.min(np.sum(axis[:length]*shaft[:length], axis=-1)) < .92:
        raise ValueError('Landing must use the same supporting grip as the flight')
    correction = u.legacy.arc(axis, shaft)
    align = np.sin(np.pi*np.clip(np.arange(len(y))/length, 0, 1))**.5
    desired = ER.qmul(u.qexp(align[:, None]*u.qlog(correction)), world[:, hand])
    rot[:, hand] = ER.qmul(ER.qinv(world[:, ER.S_PARENTS[hand]]), desired)
    center = p[:, hand]+ER.qrot(desired, np.asarray(profile['center_in_hand']))
    off = ER.qrot(ER.qinv(world[:, u.WEAPON]), center-p[:, u.WEAPON])
    off[:, 1] = 0
    if u.norm(off[:length]).max() > 2:
        raise ValueError('Landing is not a continuous two-handed grip')
    u.legacy.solve_arm('L', p[:, hand]-ER.qrot(world[:, u.WEAPON], off), pos, rot)
    continuous_twists(rot)
    y[1:length, EDIT, 4:8] = rot[1:length, EDIT]
    y[:, EDIT, 4:8] = u.stable_signs(u.unit(y[:, EDIT, 4:8]))
    return y


def directions():
    axes = np.array([a for a in product((0., -1., 1.), repeat=3) if any(a)])
    return u.unit(axes[np.argsort(u.norm(axes), kind='stable')])


def search(x, shape, geometry, region, frames):
    keys = np.arange(len(x))
    lo, hi = min(frames)/2, max(frames)/2
    weights = taper(keys, lo, hi)
    # Reject at a few known bad samples first. Recheck the whole affected window
    # on the accepted candidate. All other body shapes are checked separately.
    sample = np.unique(np.array(frames)[np.linspace(0, len(frames)-1, min(len(frames), 7)).astype(int)])/2
    window = np.arange(max(0, lo-12), min(len(x)-.5, hi+12.5), .5)
    for angle in (1., 2., 3., 4.5, 6., 8., 10.):
        for turn in directions()*angle:
            trial = adjust(x, region, turn, weights)
            if trial is None:
                continue
            if measure(shape, geometry, interpolate(trial, sample))['collisions']:
                continue
            if measure(shape, geometry, interpolate(trial, window))['collisions']:
                continue
            return trial, turn.tolist()
    if region == 'weapon_body':
        # If the supporting hand is off the hilt, avoid dragging it with the
        # weapon. Test a bounded rotation about the dominant wrist instead.
        rot = u.unit(x[:, :, 4:8])
        p, q = ER.fk(ER.S_PARENTS, x[:, :, :3], rot)
        palm = ER.qrot(ER.qinv(q[:, u.WEAPON]), u.legacy.center(p, 'L')-p[:, u.WEAPON])
        amount = np.clip((u.norm(palm[:, [0, 2]])-5)/16, 0, 1)
        free = amount**2*(3-2*amount)*weights
        hand = u.ARMS['R'][-1]
        if np.max(free) > .5:
            for angle in (2., 4., 6., 8., 10., 12.):
                for turn in directions()*angle:
                    trial = x.copy()
                    out = rot.copy()
                    out[:, hand] = ER.qmul(rot[:, hand], u.qexp(np.radians(free[:, None]*turn)))
                    continuous_twists(out)
                    trial[:, EDIT, 4:8] = u.stable_signs(u.unit(out))[:, EDIT]
                    if not measure(shape, geometry, interpolate(trial, sample))['collisions'] and not measure(
                            shape, geometry, interpolate(trial, window))['collisions']:
                        return trial, {'wrist': turn.tolist()}
    return x, None


def run(args):
    record = json.loads((args.root/'build.json').read_text())
    if set(args.action or ()) - record.keys() or (args.approach and args.approach[0] not in (args.action or record)):
        raise ValueError('Unknown action or approach outside selected actions')
    if any(args.out.resolve().is_relative_to(root.resolve()) for root in
           (u.MODS.parent, Path(__file__).resolve().parents[1]/'mods', args.root)):
        raise ValueError('Choose a separate staging folder outside the game profile and input')
    geometry = [(u.WEAPON, weapon_geometry(m)) for m in models(args.category)]
    shapes = {label: body(label) for label in args.body}
    args.out.mkdir(parents=True, exist_ok=True)
    for name in sorted(record, key=lambda n: (n.endswith('LandShort'), n)):
        if args.action and name not in args.action:
            continue
        entry = record[name]
        rel = entry['main']
        clip, x, digest = read(args.root/rel)
        x[:, EDIT, 4:8] = smooth_fit(x[:, :, 4:8], clip)[:, EDIT].astype('<f4')
        if name.endswith('LandShort'):
            air = args.out/record[name.removesuffix('LandShort')]['main']
            x = bridge(x, read(air)[1], json.loads(PROFILES.read_text())[args.category])
        moves = []
        for label, mesh in shapes.items():
            samples = np.arange(len(x)*2-1)/2.
            before = measure(mesh, geometry, interpolate(x, samples))
            for region in ('left_body', 'right_body', 'weapon_body'):
                frames = before['hits'].get(region, [])
                if not frames:
                    continue
                # Disjoint contacts can require opposite IK corrections. A 12-key
                # falloff must never drag a clean section along with two contacts.
                for interval in np.split(frames, np.flatnonzero(np.diff(frames) > 24)+1):
                    x, turn = search(x, mesh, geometry, region, interval.tolist())
                    moves.append([label, region, int(interval[0])/2, int(interval[-1])/2, turn])
                    print(name, moves[-1], flush=True)
        if args.approach and args.approach[0] == name:
            lean, yaw = map(float, args.approach[1:])
            x = x.astype('<f4').astype(float)
            x[:, :, 4:8] = approach(x, clip, lean, yaw)
            moves.append(['approach', lean, yaw])
        shoulders = check_shoulders(x[:, :, :3], x[:, :, 4:8])
        if any(move[-1] is None for move in moves):
            raise ValueError(f'{name}: unresolved mesh contacts: {moves}')
        for path in entry['paths']:
            write(EC/path, args.out/path, x[:, :, 4:8], a.read_interleaved(EC/rel)[3])
        entry['refinement'] = dict(input_sha256=digest, moves=moves, shoulders=shoulders,
                                   arms=bend_report(x[:, :, 4:8], ARM),
                                   twists=bend_report(x[:, :, 4:8], TWIST))
        print(name, 'done', flush=True)
    (args.out/('feedback-'+'-'.join(args.action or ['all'])+'.json')).write_text(json.dumps(record, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--class', dest='category', default='Greatsword')
    parser.add_argument('--body', nargs='+', default=['male_0', 'male_1', 'female_1'])
    parser.add_argument('--action', nargs='+')
    parser.add_argument('--approach', nargs=3, metavar=('ACTION', 'LEAN', 'YAW'),
                        help='Bounded torso adjustment in degrees at the start of one strike')
    parser.add_argument('--out', type=Path, required=True)
    run(parser.parse_args(sys.argv[sys.argv.index('--')+1:]))
