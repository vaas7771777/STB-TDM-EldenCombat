"""Fit EC ground axes and the shared mace/club sprint on the STB skeleton.

Run with Blender Python. Pass a pristine EC 43ff73d mod root as --source.
Only existing FK rotation tracks are modified, including directional intros.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import numpy as np

import universal_retarget_stb as z
from universal_retarget_stb import ER as er, u, a
import retarget_pairs as pairs
from retarget_scan import rows
from retarget_reference import alignment
from retarget_pair_head import head_axes, target_head
from hkx_reader import Clip
from hkx_audit import timeline
import short_weapon_fit as short

UP = np.array([0., 0., 1.])
END = {'L': a.SHIELD, 'R': u.WEAPON}
# Union of the iron and steel envelopes, including the back of the axe,
# the iron club's thick shaft and the tips of the steel mace flanges.
SHAPES = {
    'Waraxe': (((-4., -12., 0.), (0., -3., 0.), 2.4),
               ((0., -11., 0.), (0., 33., 0.), 2.2),
               ((-7., 13., 0.), (-11., 32., 0.), 3.2),
               ((-12., 27., 0.), (-10., 40., 0.), 3.0),
               ((-11., 30., 0.), (8., 30., 0.), 3.7),
               ((-7., 36., 0.), (3., 39., 0.), 3.0)),
    'Mace': (((0., -13., 0.), (0., 23., 0.), 2.3),
             ((0., 18., 0.), (0., 33., 0.), 3.9),
             ((.5, 33., 0.), (.5, 42., 0.), 7.6)),
}
ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIGEST = 'b56d615a75f2ff9b66c29220276a084cd764d6c1fe0d4a2ee7714635c80e0408'
TRACKS = z.PLACEMENT + z.TWIST


@lru_cache(None)
def hull(cat):
    """Support points of the equipped NIF in local weapon coordinates."""
    points = a.weapon_points(cat)
    sample = np.linspace(-1., 1., 9)
    directions = np.stack(np.meshgrid(sample, sample, sample), axis=-1).reshape(-1, 3)
    directions = directions[np.abs(directions).max(axis=1) == 1.]
    return points[np.unique((points@directions.T).argmax(axis=0))]


def joint_angle(p, shoulder, elbow, hand):
    dot = (u.unit(p[:, elbow]-p[:, shoulder])*u.unit(p[:, hand]-p[:, elbow])).sum(-1)
    return np.arccos(np.clip(dot, -1., 1.))


def reference(action, x):
    key = action.source
    joints, bank = pairs.bevy()
    points = bank[key][1]
    gp, _ = er.er_globals(key, len(points))
    error = abs(gp[:, [er.E_IDX[j] for j in joints]]-points).max()
    if error > .0001:
        raise ValueError((key, 'Bevy joint mismatch', error))
    calibration = er.left_blade_fix(u.legacy.cal)[0] if action.left else u.legacy.cal
    _, local = er.retarget(key, len(points), calibration)
    ts, stats = alignment(x, local)
    # EC cuts the source recovery early. Check only the live interval.
    if stats['offset_30fps'] or stats['median_deg'] > 3. or ts[-1] != (len(x)-1)/2:
        raise ValueError((key, 'different source or crop', stats))
    p = np.zeros_like(x[:, :, :3])
    for name, joint in er.BODY.items():
        p[:, er.S_IDX[name]] = u.interpolate(points[:, joints.index(joint)], ts)
    head = target_head(key, x, head_axes({key})[key])
    return p, u.interpolate(local, ts, True), head


class GroundFit(short.ShortFit):
    """Solve both elbow hinges with the head trajectories and swept NIF envelopes."""
    def features(self, ids, delta):
        p, q = self.fk(ids, delta)
        def local(bone):
            return er.qmul(self.raw[ids, None, bone], u.qexp(delta[..., self.slot[bone], :]))
        out = []
        wrists = []
        for side, (_, upper, fore, hand) in u.ARMS.items():
            f = self.targets[side]
            elbow, wrist = [p[..., self.mapping[i], :] for i in (fore, hand)]
            wrists.append(wrist)
            hinge = er.qrot(local(fore), UP)
            palm = er.qrot(local(hand), UP)
            goal = f['hinge'][ids, None]
            drive = f['drive'][ids, None, None]
            out.extend([(elbow-f['elbow'][ids, None])/6.,
                        (wrist-f['wrist'][ids, None])/6.,
                        (hinge-goal)*([11., 4.5, 4.5]+drive*[4., 9., 9.]),
                        np.minimum(hinge[..., 1:2]-.10, 0.)*14.,
                        np.minimum(palm[..., 2:]-.71, 0.)*16.])
            if 'tip' in f:
                j = self.mapping[END[side]]
                axis = er.qrot(q[..., j, :], short.SHAFT)
                head = p[..., j, :]+er.qrot(q[..., j, :], short.HEAD[self.cat])
                w = f['strike'][ids, None, None]
                out.extend([(head-f['tip'][ids, None])*(.042+.30*w+.38*drive),
                            (axis-f['axis'][ids, None])*(3.+6.*w)])
                up = er.qrot(er.qinv(q[..., j, :]), UP)
                ground = p[..., j, 2:]+(up@hull(self.cat).T).min(axis=-1, keepdims=True)
                out.append(np.minimum(ground-f['floor'], 0.)*2.)
                if self.cat == 'Waraxe':
                    edge = er.qrot(q[..., j, :], short.EDGE)
                    out.append((edge-f['edge'][ids, None])*(1.8+w*4.))
        if 'span' in self.targets:
            span = u.norm(wrists[0]-wrists[1])[..., None]
            out.append(np.maximum(0., span-self.targets['span'][ids, None, None])*.65)
        return np.concatenate(out, axis=-1)


def objectives(act, p, q, ref, initial, hits, dt):
    time = np.arange(len(p))*dt
    sprint = act.name == 'PairedRun'
    goal = {}
    if sprint:
        # Keep the second hand moving through the crossing. Open briefly
        # for each hit instead of leaving both elbows extended throughout.
        w = np.maximum.reduce([np.exp(-.5*((time-t)/.070)**2) for t, *_ in hits])
        goal['span'] = 68.+13.*w
    for side, (_, upper, fore, hand) in u.ARMS.items():
        angle = joint_angle(ref, upper, fore, hand)
        strike = np.zeros(len(time))
        for t, which, *_ in hits:
            if which == side:
                strike = np.maximum(strike, np.exp(-.5*((time-t)/.060)**2))
        if sprint:
            angle = np.maximum(angle, np.radians(65.-48.*strike))
        angle = np.clip(angle, np.radians(8.), np.radians(136.))
        hinge = np.column_stack((np.zeros(len(angle)), np.sin(angle), np.cos(angle)))
        goal[side] = dict(hinge=hinge, elbow=initial[:, fore], wrist=initial[:, hand],
                          drive=strike if reach_cut(act, side) else np.zeros(len(time)))
        if not (act.left if side == 'L' else act.right):
            continue
        bone = END[side]
        # A steep two-axe finish needs extra room for the blade edge
        # between keys during the downward rotation.
        goal[side].update(strike=strike, floor=5. if act.name == 'PairedLight4' else 1.6,
                          axis=er.qrot(q[:, bone], short.SHAFT),
                          edge=er.qrot(q[:, bone], short.EDGE),
                          tip=p[:, bone]+er.qrot(q[:, bone], short.HEAD[act.category]))
    return goal


def reach_cut(act, side):
    return (act.name.startswith('Heavy2') or act.name in ('LeftLight2', 'LeftLight4')
            or act.name == 'PairedLight4' and side == 'R')


# Fitted intervals on the original EC keys. Each entry is (side, first,
# last, fade, upper-arm swing XYZ, compensated clavicle yaw), in degrees.
# The capsule model omits the armpit seam, bent haft and outer axe corners.
TRIM = {
    'Heavy1': [('R', 77, 82, 12, (0, 0, -6), 13)],
    'Heavy1Charge': [('R', 132, 139, 12, (0, 0, -6), 10)],
    'PairedLight1': [('L', 5, 8, 8, (21, 0, 0), 0),
                     ('R', 4, 9, 8, (-4, -10, -5), 0)],
    'LeftLight1': [('L', 64, 68, 8, (4, 0, 0), 0)],
    'LeftLight2': [('L', 31, 34, 8, (0, 0, 0), -14),
                   ('R', 28, 34, 8, (0, 0, 7), 0)],
    'LeftLight3': [('L', 57, 66, 8, (4, 0, 0), 0)],
    'LeftLight4': [('L', 0, 2, 8, (4, 0, 0), 0),
                   ('L', 30, 33, 8, (0, -9, 0), -5),
                   ('R', 31, 36, 8, (0, -7, 0), 0)],
    'Light4': [('R', 30, 33, 8, (0, 0, 0), 11),
               ('L', 31, 36, 8, (0, 7, 0), 0)],
    'Light5': [('L', 10, 20, 9, (0, 0, -4), 0)],
}


def finish(act, pos, solved):
    frame = np.arange(len(pos))
    for side, lo, hi, pad, swing, yaw in TRIM.get(act.name, ()):
        distance = np.maximum(lo-frame, frame-hi)
        weight = np.cos(.5*np.pi*np.clip(distance/pad, 0., 1.))**2
        clav, upper = u.ARMS[side][:2]
        tilt = u.qexp(np.radians(weight[:, None]*swing))
        shift = u.qexp(np.radians(weight[:, None]*[0., 0., yaw]))
        arm = er.qmul(tilt, er.qmul(solved[:, clav], solved[:, upper]))
        solved[:, clav] = er.qmul(shift, solved[:, clav])
        solved[:, upper] = er.qmul(er.qinv(solved[:, clav]), arm)
    z.continuous_twists(solved, upper_step=34.)
    solved = u.stable_signs(u.unit(solved))
    z.check_shoulders(pos, solved)
    return solved


def fit(act, x, clip, verbose=False):
    pos, active = x[:, :, :3].copy(), u.unit(x[:, :, 4:8])
    if act.left:
        pos[:, a.SHIELD], active[:, a.SHIELD] = a.shield_transform(act.right, act.left)
    ref, source, gaze = reference(act, x)
    errors, warnings, hits = timeline(clip, 'ground')
    if errors or warnings or not hits:
        raise ValueError((act, errors, warnings, hits))
    p, q = er.fk(er.S_PARENTS, pos, active)
    paired = bool(act.left and act.right)
    lean = None if paired else (49., 16.)
    if act.name == 'PairedLight4':
        lean = (68., 18.)
    base = z.fit_spine(pos, active, ref, lean_limit=lean)
    corrected = z.skyrim_shoulders(source)
    # Allow protraction only on the cutting side at contact. The anatomical
    # bounds are applied afterwards so the reach cannot collapse the shoulders.
    for t, side, *_ in hits:
        if reach_cut(act, side):
            clav, upper = u.ARMS[side][:2]
            drive = np.exp(-.5*((np.arange(len(pos))*clip.dt-t)/.107)**2)
            delta = u.qlog(er.qmul(er.qinv(corrected[:, clav]), active[:, clav]))
            turn = u.qexp(delta*(.85*drive[:, None]))
            corrected[:, clav] = er.qmul(corrected[:, clav], turn)
            corrected[:, upper] = er.qmul(er.qinv(turn), corrected[:, upper])
    calibrated = z.fit_clavicles(pos, corrected)
    base[:, z.ARM] = calibrated[:, z.ARM]
    base = u.stable_signs(u.unit(base))
    for _ in range(2):
        r = base[:, z.ARM]
        base[1:-1, z.ARM] = u.unit(.22*r[:-2]+.56*r[1:-1]+.22*r[2:])
    chest = er.fk(er.S_PARENTS, pos, base)[1][:, 26]
    base[:, [35, 36]] = z.fit_head(chest, gaze, preserve_look=True)
    # Seed the crossing on the free side of the opposite arm. The contact
    # solve cannot move a weapon through an arm to escape a local minimum.
    time = np.arange(len(pos))*clip.dt
    if act.name == 'PairedRun':
        w = np.exp(-.5*((time/hits[1][0]-.93)/.092)**2)
        turn = w[:, None]*[0., 0., 54.]
    elif act.name == 'PairedLight4':
        w = np.exp(-.5*((time/hits[1][0]-.87)/.088)**2)
        turn = w[:, None]*[0., -26., 24.]
    elif act.name == 'LeftLight4':
        w = np.exp(-.5*((time/hits[0][0]-.81)/.155)**2)
        turn = w[:, None]*[23., -22., 0.]
    else:
        turn = None
    if turn is not None:
        clav, upper, _, _ = u.ARMS['L']
        rot = er.qmul(er.qinv(base[:, clav]), er.qmul(u.qexp(np.radians(turn)), base[:, clav]))
        base[:, upper] = er.qmul(rot, base[:, upper])
    init = er.fk(er.S_PARENTS, pos, base)[0]
    goal = objectives(act, p, q, ref, init, hits, clip.dt)
    shape = SHAPES[act.category]
    grip = u.Grip((-12, 12), shape if act.right else (), None,
                  shape if act.left else (), weapon_limb_checks=True)
    solved = short.optimize(act.category, pos, base, goal, grip, 'anatomy',
                            verbose, GroundFit, short.JOINTS)
    return finish(act, pos, solved)


def jobs(source):
    groups = {}
    for path in sorted((source/pairs.OAR).glob('Waraxe*/**/*.hkx')):
        rel = path.relative_to(source)
        if a.class_prefix(rel.parts[len(pairs.OAR.parts)]) != 'Waraxe':
            continue
        groups.setdefault(a.identify(rel), []).append(rel)
    for act, paths in groups.items():
        if 'Jump' not in act.name:
            yield act, paths
    rel = pairs.OAR/'Mace Paired1'/pairs.RUN
    yield a.identify(rel), [rel]


def build(job):
    act, paths, source, out, verbose = job
    main = min((p for p in paths if not p.stem.endswith('Intro')), key=lambda p: (len(p.name), str(p)))
    clip = Clip((source/main).read_bytes())
    x = rows(clip)
    solved = fit(act, x, clip, verbose)
    for path in paths:
        z.write(source/path, out/path, solved, x, tracks=TRACKS)
        if act.name.startswith('Paired'):
            from retarget_paired_posture import refit_generated
            step = 'run' if act.name == 'PairedRun' else int(act.name.removeprefix('PairedLight'))
            refit_generated(act.category, step, out/path, verbose)
    print(act.category, act.name, len(paths), 'files', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--out', type=Path, default=ROOT/'build/waraxe-anatomy/stage')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--only', nargs='+')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args()
    if args.source.resolve() == args.out.resolve():
        parser.error('Use a separate output directory')
    groups = list(jobs(args.source))
    inputs = sorted((p for _, paths in groups for p in paths), key=lambda p: p.as_posix())
    digest = sha256()
    for path in inputs:
        digest.update(path.as_posix().encode()+b'\0'+sha256((args.source/path).read_bytes()).digest())
    if digest.hexdigest() != SOURCE_DIGEST:
        parser.error('Expected unmodified ground templates from 43ff73d. Do not fit a second time.')
    batch = [(a0, paths, args.source, args.out, args.verbose) for a0, paths in groups
             if not args.only or a0.category[0]+a0.name in args.only]
    if not batch or args.only and set(args.only) != {v[0].category[0]+v[0].name for v in batch}:
        parser.error('Unknown action')
    if args.jobs == 1:
        for j in batch:
            build(j)
    else:
        with ProcessPoolExecutor(args.jobs) as pool:
            list(pool.map(build, batch))
