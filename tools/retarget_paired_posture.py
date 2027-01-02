"""Rebuild paired ground attacks from pre-posture STB poses, using Blender Python."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from hkx_audit import timeline
from hkx_reader import Clip
from retarget_scan import rows
import retarget_pairs as pairs
from retarget_waraxe import END, SHAPES, TRACKS, UP, hull
import short_weapon_fit as short
import universal_retarget_stb as z
from universal_retarget_stb import ER as er, a, u

SOURCE = 'd149ec65e8d3ca08054e437564daa9db88f23239546ab75457c7a88f438bd1db'


def clips():
    for cat, steps in [('Waraxe', 4), ('Mace', 3)]:
        for i in range(1, steps+1):
            yield cat, i, pairs.OAR/f'{cat} Paired{i}'/pairs.CW
        yield cat, 'run', pairs.OAR/f'{cat} Paired1'/pairs.RUN


@lru_cache(None)
def stance():
    # The OAR idle covers matching axe pairs and matching type-4 pairs only.
    path = pairs.MOD/pairs.OAR/'Mace Paired Idle/dw1hm1hmidle.hkx'
    return rows(Clip(path.read_bytes()))[0]


def reference(cat, step, clip, x):
    reaper = cat == 'Mace' and step != 'run'
    if reaper:
        # The three Reaper cuts use a shared cycle but different cancel times.
        steps, left, windows = pairs.ground_timing(cat)
        move = steps[step-1]
        key = move['source']
        clock = np.arange(clip.frames)*clip.dt*left[step-1]/windows[step-1]
        clock = np.minimum(clock, int(move['cancel_move'])+pairs.ec.TAIL)
    else:
        folder = pairs.OAR/f'{cat} Paired{1 if step == "run" else step}'
        key = a.identify(folder/(pairs.RUN if step == 'run' else pairs.CW)).source
        clock = np.arange(clip.frames)*.5
    joints, bank = pairs.bevy()
    bevy = bank[key][1]
    gp, gq = er.er_globals(key, len(bevy))
    err = np.max(abs(gp[:, [er.E_IDX[j] for j in joints]]-bevy))
    if err > .0001 or clock[-1] > len(gp)-1+.001:
        raise ValueError((key, 'source and Rust/Bevy reference disagree', err, clock[-1]))
    _, raw = er.retarget(key, len(gp), er.left_blade_fix(u.legacy.cal)[0])
    legs = u.interpolate(raw[:, a.LEGS], clock, True)
    delta = er.angle(er.qmul(er.qinv(legs), u.unit(x[:, a.LEGS, 4:8])))
    if np.median(delta) > 2. or np.percentile(delta, 95) > 4.:
        raise ValueError((key, 'unexpected pose clock'))
    source = gq[:, [er.E_IDX[er.BODY[er.S_NAMES[j]]] for j in z.CHEST]]
    # The Reaper cuts already have a short-weapon spine solve. Keep its
    # reduced lift while borrowing the turn and forward lean from ER.
    return u.interpolate(source, clock, True), .57 if reaper else 0.


def recovery_envelope(time, hits):
    start = max(max(h[4] for h in hits)+.12, time[-1]-.52)
    if time[-1]-start < .20:
        raise ValueError('No safe interval for guard recovery')
    w = np.clip((time-start)/(time[-1]-start), 0., 1.)
    return w**3*(10.-15.*w+6.*w*w)


class PostureFit(short.ShortFit):
    """Preserve the two independent head paths, the edge and the wrist hinge."""
    def features(self, ids, delta):
        p, q = self.fk(ids, delta)
        result = []
        wrists = []
        for side, (_, upper, fore, hand) in u.ARMS.items():
            f = self.targets[side]
            def axis(j):
                rotation = er.qmul(self.raw[ids, None, j], u.qexp(delta[..., self.slot[j], :]))
                return er.qrot(rotation, UP)
            palm, hinge = axis(hand), axis(fore)
            j = self.mapping[END[side]]
            point = p[..., j, :]+er.qrot(q[..., j, :], short.HEAD[self.cat])
            shaft = er.qrot(q[..., j, :], short.SHAFT)
            elbow, wrist = [p[..., self.mapping[i], :] for i in (fore, hand)]
            wrists.append(wrist)
            drive = f['drive'][ids, None, None]
            up = er.qrot(er.qinv(q[..., j, :]), UP)
            floor = p[..., j, 2:]+(up@hull(self.cat).T).min(axis=-1, keepdims=True)
            result += [(point-f['tip'][ids, None])*(.055+1.85*drive),
                       (shaft-f['axis'][ids, None])*(3.+19.*drive),
                       (elbow-f['elbow'][ids, None])/5., (wrist-f['wrist'][ids, None])/4.,
                       (hinge-f['hinge'][ids, None])*[17., 3., 3.],
                       np.minimum(hinge[..., 1:2]-.10, 0.)*14.,
                       np.minimum(palm[..., 2:]-.69, 0.)*20.,
                       np.minimum(floor-1.6, 0.)*2.]
            if self.cat == 'Waraxe':
                result.append((er.qrot(q[..., j, :], short.EDGE)-f['edge'][ids, None])*(3.+10.*drive))
            if 'carry' in f:
                # The left mace must still clear the face on the way back.
                inward = point[..., :1]-f['lateral'][ids, None, None]
                result.append(np.maximum(0., inward)*f['carry'][ids, None, None])
            if 'pass' in f:
                # Leave space for the handle when a running follow-through
                # blends to a planted stance with the opposite leg forward.
                butt = p[..., j, :]-13.*shaft
                gap = butt[..., 1:2]-f['front'][ids, None, None]
                result.append(np.minimum(gap, 0.)*f['pass'][ids, None, None])
        if 'span' in self.targets:
            span = u.norm(wrists[0]-wrists[1])[..., None]
            result.append(np.maximum(0., span-self.targets['span'][ids, None, None])*.75)
        return np.concatenate(result, axis=-1)


def clear_axe_crossing(pos, rot, weight):
    """Give the raised arm room behind the shoulder, preserving the cutting arc."""
    clav, upper, _, hand = u.ARMS['R']
    bone = END['R']
    def targets():
        p, q = er.fk(er.S_PARENTS, pos, rot)
        return p, q, p[:, bone]+er.qrot(q[:, bone], short.HEAD['Waraxe'])

    _, _, goal = targets()
    lift = u.qexp(np.radians(weight[:, None]*[0., -8., -10.]))
    outward = u.qexp(np.radians(weight[:, None]*[0., 0., 6.]))
    arm = er.qmul(rot[:, clav], rot[:, upper])
    rot[:, clav] = er.qmul(lift, rot[:, clav])
    rot[:, upper] = er.qmul(er.qinv(rot[:, clav]), er.qmul(outward, arm))
    # Near extension the elbow can swivel freely about the shoulder-wrist
    # axis. Move the elbow away from the back before realigning the edge.
    z.swivel(pos, rot, 'R', -65.*weight)
    p, q, head = targets()
    swing = z._swing(u.unit(head-p[:, hand]), u.unit(goal-p[:, hand]))
    rot[:, hand] = er.qmul(er.qinv(q[:, er.S_PARENTS[hand]]), er.qmul(u.qexp(swing), q[:, hand]))


def mesh_clearance(cat, step, pos, rot, time, hits, clip):
    """Residuals on the skinned mesh around crossings and the run-to-cut blend."""
    def band(start, end, pad):
        outside = np.maximum(start-time, time-end)
        return np.cos(.5*np.pi*np.clip(outside/pad, 0., 1.))**2

    if cat == 'Waraxe' and step == 1:
        # The graph blends in from idle as the left axe is drawn across
        # the body. Do not pack the entire wind-up into the last few keys.
        if min(h[3] for h in hits) <= .30:
            raise ValueError('Wind-up overlaps first contact')
        z.soften_windup(rot, list(u.ARMS['L'][1:]), clip.dt, .17, .30, 20)
    if cat == 'Waraxe' and step == 4:
        first, mark = [h[0] for h in hits if h[1] == 'L']
        z.swivel(pos, rot, 'R', 14.*band(mark-.016, mark+.016, .11), shoulder=True)
        dt = clip.dt
        clear_axe_crossing(pos, rot, band(mark-2*dt, mark+dt, 6*dt))
        # Open the left shoulder slightly during the earlier backswing.
        clav, upper = u.ARMS['L'][:2]
        arm = er.qmul(rot[:, clav], rot[:, upper])
        turn = band(first-5*dt, first-2*dt, 6*dt)
        rot[:, clav] = er.qmul(u.qexp(np.radians(3.*turn[:, None])*UP), rot[:, clav])
        rot[:, upper] = er.qmul(er.qinv(rot[:, clav]), arm)
    if cat == 'Mace' and step == 2:
        mark = np.mean([h[0] for h in hits])
        z.swivel(pos, rot, 'L', -5.*band(mark-.053, mark-.006, .11), shoulder=True)
    if cat == 'Waraxe' and step == 'run':
        # The right pommel otherwise grazes the knee on a late chain into #2.
        mark = min(clip.times('AttackWinStart', 'AttackWinStartLeft'))
        lift = 7.*band(mark+.17, mark+.25, .10)
        clav, upper, _, _ = u.ARMS['R']
        _, world = er.fk(er.S_PARENTS, pos, rot)
        delta = u.qexp(np.radians(lift[:, None])*[1., 0., 0.])
        rot[:, upper] = er.qmul(er.qinv(world[:, clav]), er.qmul(delta, world[:, upper]))
        # Carry excess wrist pronation into the nearly straight left arm.
        # Swivel keeps both the position and orientation of the axe fixed.
        hand = u.ARMS['L'][-1]
        roll = np.degrees(z.axial_roll(rot, hand, u.unit(er.S_REF[hand, :3])))
        excess = .55*np.sign(roll)*np.maximum(abs(roll)-130., 0.)
        for _ in range(5):
            excess[1:-1] += .25*np.diff(excess, 2)
        z.swivel(pos, rot, 'L', excess)


def check_fit(cat, pos, before, solved, hits, dt):
    """Regression bounds calibrated for these short weapons and this paired idle."""
    z.check_shoulders(pos, solved)
    if cat == 'Waraxe':
        # A slow half-turn still collapses a skinned arm. Bound the total
        # deflection from bind independently of the per-key velocity.
        for j, limit in ((54, 71.), (58, 71.), (55, 23.), (59, 23.), (52, 166.), (56, 166.)):
            delta = er.qmul(solved[:, j], er.qinv(er.S_REF[j, 4:8]))
            peak = np.max(er.angle(u.unit(delta)))
            if not np.isfinite(peak) or peak > limit:
                raise ValueError((cat, er.S_NAMES[j], 'excessive skin roll', peak))
    pitch = z.chest_pitch(pos, solved)
    if not np.isfinite(pitch).all() or np.max(abs(pitch[:, 1])) >= 12.:
        raise ValueError((cat, 'chest relative to spine', pitch[:, 1].min(), pitch[:, 1].max()))
    # Check the swept head between keys as well as the actual hit marker.
    for marker, side, _, lo, hi, *_ in hits:
        keys = np.r_[marker, np.linspace(lo, hi, 41)]/dt
        bone = END[side]
        points = u.interpolate(pos, keys)
        def weapon(rot):
            p, q = er.fk(er.S_PARENTS, points, u.interpolate(rot, keys, True))
            return p[:, bone]+er.qrot(q[:, bone], short.HEAD[cat])
        shift = u.norm(weapon(solved)-weapon(before))
        if not np.isfinite(shift).all() or shift[0] > 2. or shift.max() > 3.:
            raise ValueError((cat, side, marker, 'weapon displacement', shift[0], shift.max()))


def fit(cat, step, clip, x, verbose=False):
    errors, warnings, hits = timeline(clip, 'ground')
    if errors or warnings or {h[1] for h in hits} != {'L', 'R'}:
        raise ValueError((cat, step, errors, warnings, hits))
    pos, local = x[:, :, :3].copy(), u.unit(x[:, :, 4:8])
    pos[:, a.SHIELD], local[:, a.SHIELD] = a.shield_transform(cat, cat)
    source, weight = reference(cat, step, clip, x)
    time = np.arange(clip.frames)*clip.dt
    recovery = recovery_envelope(time, hits)
    if step == 1:
        recovery += .85*np.cos(.5*np.pi*np.minimum(1., time/.17))**2
    base = z.fit_posture(pos, local, source, stance(), recovery, source_weight=weight)
    p, q = er.fk(er.S_PARENTS, pos, local)
    pb, qb = er.fk(er.S_PARENTS, pos, base)
    targets = {}
    for side, (_, upper, fore, hand) in u.ARMS.items():
        bone = END[side]
        # Hold the original head and blade plane throughout the collision
        # window. Away from the cut, let the weapon follow the new stance.
        drive = np.maximum.reduce([np.exp(-.5*(np.maximum(0., np.maximum(lo-time, time-hi))/.052)**2)
                                   for _, which, _, lo, hi, *_ in hits if which == side])
        t = drive[:, None]
        centre = t*p[:, bone]+(1-t)*pb[:, bone]
        frame = z.rotation_mix(qb[:, bone], q[:, bone], drive)
        hinge = er.qrot(base[:, fore], UP)
        hinge[:, 0] *= .28
        targets[side] = dict(tip=centre+er.qrot(frame, short.HEAD[cat]),
                             axis=er.qrot(frame, short.SHAFT), edge=er.qrot(frame, short.EDGE),
                             drive=drive, hinge=u.unit(hinge),
                             wrist=pb[:, hand], elbow=pb[:, fore])
        if side == 'L' and cat == 'Mace' and step in (2, 3):
            targets[side]['lateral'] = (p[:, bone]+er.qrot(q[:, bone], short.HEAD[cat]))[:, 0]
            targets[side]['carry'] = .55*(1.-recovery)*np.clip((time-max(h[4] for h in hits))/.10, 0., 1.)
    if step == 'run':
        targets['span'] = np.maximum(68., u.norm(p[:, 38]-p[:, 39]))
        phase = time/time[-1]
        thigh = er.S_IDX['NPC R Thigh [RThg]']
        targets['R']['front'] = p[:, thigh, 1]+19.
        targets['R']['pass'] = np.exp(-.5*((phase-.764)/.047)**2)
    shape = SHAPES[cat]
    grip = u.Grip((-12, 12), shape, None, shape, weapon_limb_checks=True)
    solved = short.optimize(cat, pos, base, targets, grip, 'anatomy', verbose, PostureFit, short.JOINTS)
    # Relax the conservative arm capsules into the mesh-verified idle.
    solved[:, short.JOINTS] = z.rotation_mix(solved[:, short.JOINTS], base[:, short.JOINTS],
                                            recovery[:, None]**3)
    mesh_clearance(cat, step, pos, solved, time, hits, clip)
    z.continuous_twists(solved, upper_step=27., forearm_step=24., spread_roll=cat == 'Waraxe')
    solved = u.stable_signs(u.unit(solved))
    check_fit(cat, pos, local, solved, hits, clip.dt)
    return solved


def process(job):
    cat, step, src, dst, verbose = job
    clip = Clip(src.read_bytes())
    x = rows(clip)
    solved = fit(cat, step, clip, x, verbose)
    z.write(src, dst, solved, x, tracks=TRACKS)
    print(cat, step, 'chest', z.chest_pitch(x[:, :, :3], solved)[-1].round(2), flush=True)


def refit_generated(cat, step, path, verbose=False):
    """Run once, on a fresh output of the weapon-specific generator."""
    with TemporaryDirectory(dir=path.parent) as temp:
        result = Path(temp)/path.name
        process((cat, step, path, result, verbose))
        result.replace(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--out', type=Path, default=pairs.ROOT/'build/paired-posture/stage')
    parser.add_argument('--only', nargs='+')
    parser.add_argument('--jobs', type=int, default=3)
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args()
    digest = sha256()
    for path in sorted((path for _, _, path in clips()), key=lambda p: p.as_posix()):
        digest.update(path.as_posix().encode()+b'\0'+sha256((args.source/path).read_bytes()).digest())
    if digest.hexdigest() != SOURCE or args.out.resolve() == args.source.resolve():
        parser.error('Use the nine original paired clips from 9b9f5d6 and a separate output directory')
    batch = [(cat, step, args.source/path, args.out/path, args.verbose)
             for cat, step, path in clips() if not args.only or cat[0]+str(step) in args.only]
    if not batch or args.only and set(args.only) != {cat[0]+str(step) for cat, step, *_ in batch}:
        parser.error('Unknown action')
    if args.jobs == 1:
        for job in batch:
            process(job)
    else:
        with ProcessPoolExecutor(args.jobs) as pool:
            list(pool.map(process, batch))
