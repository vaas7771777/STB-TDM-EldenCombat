"""Coupled arm pass for the STB universal retargeter. See RETARGET.md."""
from pathlib import Path
import argparse
import json
import shutil
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256

import numpy as np

import universal_retarget_stb as z
from universal_retarget_stb import ER as er, u, a
import retarget_pairs as pairs
import retarget_waraxe as axes
import short_weapon_fit as short
from hkx_reader import Clip
from hkx_audit import timeline, classify
from retarget_scan import rows
from retarget_reference import alignment
from hkx_profiles import OAR

X, Y, Z = np.eye(3)
TRACKS = z.ARM+z.TWIST
SWORD = 'DLC LightGreatsword'
HILT = (((-3.5, -18.4, 0.), (3.5, -18.4, 0.), 2.15),
        ((0., -18., 0.), (0., -2., 0.), 2.1),
        ((0., -2., 0.), (0., 14., 0.), 2.1),
        ((-9., 10., 0.), (9., 10., 0.), 1.8),
        ((0., 14., 0.), (0., 75., 0.), 2.3),
        ((0., 75., 0.), (0., 94., 0.), 1.4))


SOURCE_ID = '7bc435882e75cf93507fe08421e133bc1a3a9c6ca6d63d7bc3347b59b97c584a'
SWORD_ID = 'e34158b07ed1a96631a31dd640cfbb751282e71ae9ce18af03a25e28c8b50fb2'


def template_id(root, items):
    paths = sorted([p for _, _, group in items.values() for p in group], key=Path.as_posix)
    digest = sha256()
    for path in paths:
        digest.update(path.as_posix().encode()+b'\0'+sha256((root/path).read_bytes()).digest())
    return digest.hexdigest()


def check_templates(root, items):
    """Do not compound the fitted motion by accidentally using it as a new seed."""
    if template_id(root, items) != SOURCE_ID:
        raise ValueError('Template mismatch. Use the pre-fit Elden Combat snapshot in RETARGET.md.')


def inventory(root):
    groups = {}
    files = list((root/OAR).glob('Waraxe*/**/*.hkx'))+list((root/OAR).glob(SWORD+' */**/*.hkx'))
    for path in sorted(files):
        rel = path.relative_to(root)
        group = rel.parts[len(OAR.parts)]
        if group.startswith('Waraxe'):
            act = a.identify(rel)
            if act.category != 'Waraxe':
                raise ValueError(rel)
            name, key = 'W'+act.name, act.source
            hands = ('L' if act.left else '')+('R' if act.right else '')
        else:
            action = group[len(SWORD)+1:].replace(' ', '')
            if action == 'Sprint':
                action = 'RunHeavy' if 'Power' in path.name else 'RunLight'
            if action == 'Jump':
                action += 'Heavy' if 'Heavy' in path.name else 'Light'
                if 'Land' in path.name:
                    action += 'LandShort' if 'Short' in path.name else 'Land'
            if action in ('JumpLight', 'JumpHeavy'):
                _, row = er.extract.WEAPONS[30]
                bundle = 'a'+str(er.SRC.weapon(row)['category'])
                key = er.extract.clip_name(bundle, 33230 if 'Heavy' in action else 33030)
            else:
                key = er.action(30, action, True)['source']
            name, hands = 'G'+action, 'LR'
        groups.setdefault(name, (key, hands, []))[2].append(rel)
    return groups


def canonical(paths):
    return min((p for p in paths if not p.stem.endswith('Intro')), key=lambda p: (len(p.name), str(p)))


def read(root, paths, shield):
    clip = Clip((root/canonical(paths)).read_bytes())
    x = rows(clip)
    if shield:
        x[:, a.SHIELD, :3], x[:, a.SHIELD, 4:8] = a.shield_transform('Waraxe', 'Waraxe')
    return clip, x


def reference(name, key, x, shield):
    names, bank = pairs.bevy()
    bevy = bank[key][1]
    gp, gq = er.er_globals(key, len(bevy))
    err = np.max(abs(gp[:, [er.E_IDX[j] for j in names]]-bevy))
    if not np.isfinite(err) or err > .0001:
        raise ValueError((key, 'different Bevy source', err))
    cal = er.left_blade_fix(u.legacy.cal)[0] if shield else u.legacy.cal
    _, local = er.retarget(key, len(bevy), cal)
    start = 16 if name.endswith('LandShort') else 0
    ts, stats = alignment(x[start:], local[start//2:])
    if stats['offset_30fps'] or not stats['median_deg'] < 3. or ts[-1] != (len(x)-1-start)*.5:
        raise ValueError((name, key, 'unmatched source', stats))
    clock = np.arange(len(x))*.5
    stats['bevy_max_m'] = float(err)
    return (u.interpolate(gp, clock), u.interpolate(gq, clock, True),
            u.interpolate(local, clock, True), stats)


def dot(a, b):
    return (a*b).sum(-1, keepdims=True)


def outside(v, low, high):
    return v-np.clip(v, low, high)


def window(c, path, side):
    t = np.arange(c.frames)*c.dt
    hits = timeline(c, classify(path))[2]
    near = np.zeros_like(t)
    for mark, which, _, lo, hi, *_ in hits:
        if side == which:
            near = np.maximum(near, np.exp(-.5*(np.maximum(0., np.maximum(lo-t, t-hi))/.052)**2))
    return near


def contact_curve(gp, gq=None):
    def palm(side):
        return .5*(gp[:, er.E_IDX[side+'_Finger2']]+gp[:, er.E_IDX[side+'_Finger22']])
    # Suppress the grip only on sustained releases. A brief misalignment of
    # the source knuckles on a fast cut should not open the supporting hand.
    dist = u.norm(palm('L')-palm('R'))*u.legacy.cal['motion_scale']
    free = np.convolve((dist > 24.).astype(float), np.ones(7)/7., mode='same')
    if gq is not None and free.max() > .8:
        along = er.qrot(er.qinv(gq[:, er.E_IDX['R_Weapon']]), palm('L')-palm('R'))[:, 2]
        front = np.flatnonzero(along > 0.)
        if len(front) and np.any(dist[front[0]:] > 24.):
            free[:front[0]] = 0.
            free = np.maximum(free, z.smoothstep((np.arange(len(gp))-front[0]+8.)/8.))
    return 1.-z.smoothstep((free-.10)/.80)


def targets(name, hands, x, clip, path, source, *, rig=None):
    gp, gq, local, _ = source
    shared = name.startswith('G')
    pos, rot = x[:, :, :3], u.unit(x[:, :, 4:8])
    p, q = er.fk(er.S_PARENTS, pos, rot)
    if rig is None:
        calibrated = z.fit_clavicles(pos, z.skyrim_shoulders(local))
    else:
        calibrated = rig.local(pos, rot, source, shoulder='bounded', stride=2)
        guide, _ = er.fk(er.S_PARENTS, pos, calibrated)
    profile = json.loads(z.PROFILES.read_text())['Greatsword'] if shared else None
    goal = dict(shared=shared, profile=profile, hands=hands)
    if rig is not None:
        goal['motion_reference'] = calibrated[:, z.ARM]
        goal['sample_dt'] = clip.dt
        goal['fixed_weapon'] = shared
    if name.startswith('WPairedLight') or name == 'WPairedRun':
        # The equipped Skyrim guard is already present in these templates.
        # Ease back into it after the active frames, including both wrists.
        left = np.arange(len(x)-1, -1, -1)*clip.dt
        goal['guard'] = 24.*z.smoothstep(1.-left/.38)
        goal['settle'] = z.smoothstep((.20-left)/.175)
    if name == 'WPairedRun':
        # Keep the short-weapon sprint compact during wind-up and recovery.
        length = sum(u.norm(p[:, j]-p[:, k]) for _, j, k, _ in u.ARMS.values())
        length += sum(u.norm(p[:, j]-p[:, k]) for _, _, j, k in u.ARMS.values())
        goal['spread'] = np.maximum(.945*length, u.norm(p[:, 38]-p[:, 39])-.75)
    # Keep the support palm against the hilt on crossed double cuts.
    # A shorter blade pass through a tight turn needs stronger damping.
    goal['brake'] = 32000. if name in ('GHeavy2', 'GHeavy2Charge') else 0.
    goal['full_extension'] = name == 'GRunHeavy' or name.startswith('GJumpHeavy')
    if not shared:
        goal['hull'] = axes.hull('Waraxe')
    # These double sweeps take the shared grip past the opposite hip.
    goal['crossing'] = name in ('GHeavy2', 'GHeavy2Charge', 'GRunHeavy')
    if shared:
        palm = p[:, 38]+er.qrot(q[:, 38], np.array(profile['center_in_hand']))
        loc = er.qrot(er.qinv(q[:, 43]), palm-p[:, 43])
        goal.update(contact=contact_curve(gp, gq), slide=np.clip(loc[:, 1], -15., -10.5))
    for side, (clav, upper, fore, hand) in u.ARMS.items():
        if rig is None:
            sh, el, wr = [gp[:, er.E_IDX[side+'_'+joint]] for joint in ('UpperArm', 'Forearm', 'Hand')]
        else:
            sh, el, wr = (guide[:, j] for j in (upper, fore, hand))
        b, f = u.unit(el-sh), u.unit(wr-el)
        bend = np.arccos(np.clip(dot(b, f), -1., 1.))
        angle = np.clip(bend, np.radians(7.), np.radians(136.))
        hinge = np.hstack((np.zeros_like(bend), np.sin(angle), np.cos(angle)))
        drive = window(clip, path, 'R' if shared else side)
        mark = np.zeros(len(x))
        if shared:
            for t in clip.times('HitFrame'):
                mark = np.maximum(mark, np.exp(-.5*((np.arange(len(x))-t/clip.dt)/1.2)**2))
        axes0 = z.palm_axes(hand)
        raw = z.arm_components(rot[:, fore], rot[:, hand], axes0)
        anchor = np.unwrap(raw[4][:, 0])
        anchor -= 2*np.pi*np.round(np.median(anchor)/(2*np.pi))
        j = 43 if shared or side == 'R' else 42
        shaft = er.qrot(q[:, j], Y)
        edge = er.qrot(q[:, j], -X)
        head = np.array([0., 76., 0.]) if shared else short.HEAD['Waraxe']
        if shared:
            nominal = er.qmul(gq[:, er.E_IDX['R_Weapon']], np.array(u.legacy.cal['offsets']['Weapon']))
            favor = (.38*(1.-drive))[:, None]
            shaft = u.unit(shaft*(1.-favor)+favor*er.qrot(nominal, Y))
            edge = u.unit(edge*(1.-favor)+favor*er.qrot(nominal, -X))
        goal[side] = dict(clav=calibrated[:, clav], elbow=p[:, fore] if rig is None else el,
                          wrist=p[:, hand] if rig is None else wr,
                          upper=b, lower=f, hinge=hinge, drive=drive, mark=mark, shaft=shaft, edge=edge,
                          head=head, tip=p[:, j]+er.qrot(q[:, j], head), joint=j,
                          axes=axes0, anchor=anchor)
    return goal


class ArmFit(short.ShortFit):
    """Joint constraints are in bone space. Aim and elbow tracking use actor space."""
    def segments(self, ids, p, q):
        start, end, radii = super().segments(ids, p, q)
        # Taper the section just below the armpit. Keep both distal
        # sections active against the chest, with swept mesh verification.
        for j in (1, 1+self.per_arm):
            start[..., j, :] += .07*(end[..., j, :]-start[..., j, :])
            radii[j] -= .12
        return start, end, radii

    def features(self, ids, delta):
        p, q = self.fk(ids, delta)
        def local(j):
            return er.qmul(self.raw[ids, None, j], u.qexp(delta[..., self.slot[j], :]))
        vals, centers = [], []
        shared = self.targets['shared']
        for side, (clav, upper, fore, hand) in u.ARMS.items():
            f = self.targets[side]
            def at(k):
                return f[k][ids, None]
            cl, el, ha = local(clav), local(fore), local(hand)
            shoulder, elbow, wrist = [p[..., self.mapping[i], :] for i in [upper, fore, hand]]
            hinge, radial, dorsal, forward, roll, twist = z.arm_components(el, ha, f['axes'])
            anchor = at('anchor')[..., None]
            roll = roll-2*np.pi*np.round((roll-anchor)/(2*np.pi))
            drive = at('drive')[..., None]
            base = er.qmul(er.qinv(z.REST['LR'.index(side)]), cl)
            angle = u.norm(u.qlog(base))[..., None]
            cp = u.REF_POS[26]+er.qrot(u.REF_ROT[26], self.pos[ids, None, clav]
                                       +er.qrot(cl, self.pos[ids, None, upper]))
            centers.append(cp)
            if shared:
                # The proximal arm shares skin with the torso. Bound cross-body
                # adduction in the chest frame even when the elbow is high.
                axis = er.qrot(u.REF_ROT[26], er.qrot(er.qmul(cl, local(upper)), Z))
                inward = axis[..., :1]*(1. if side == 'L' else -1.)
                vals.append(np.maximum(inward-.445+.19*axis[..., 2:], 0.)*(86.+(255. if self.targets['crossing'] else 197.)*self.final))
                if self.targets['crossing']:
                    cap = cp+10.5*axis
                    section = cap-[(-7.65 if side == 'L' else 7.65), 5.85, 100.]
                    free = u.norm(section/[9.1, 10.85, 12.8])[..., None]
                    vals.append(np.minimum(free-1., 0.)*self.tight*1650.)
            mirror = cp*[(-1. if side == 'L' else 1.), 1., 1.]
            elbow_weights = [160.+370.*self.final+570.*self.tight, 17., 17.] if shared else (
                [160., 5., 5.] if self.targets['brake'] else [42., 3., 3.])
            vals += [outside(mirror, [12., -8., 103.5], [15.65, 4.7, 112.])*(23. if shared else 10.),
                     np.maximum(angle-.76, 0.)*(850. if self.targets['crossing'] else 525. if shared else 117.),
                     u.qlog(er.qmul(er.qinv(at('clav')), cl))*3.,
                     (u.unit(elbow-shoulder)-at('upper'))*(14. if shared else 8.),
                     (u.unit(wrist-elbow)-at('lower'))*(6. if shared else 3.1),
                     (wrist-at('wrist'))*.105, (elbow-at('elbow'))*.085,
                     (hinge-at('hinge'))*elbow_weights,
                     np.minimum(hinge[..., 1:2]-.10, 0.)*self.extension,
                     np.minimum(hinge[..., 2:]+.75, 0.)*25.,
                     outside(radial, -.52, .285)*(88.+160.*self.final+165.*self.tight if shared else 30.),
                     outside(dorsal, -.48, .625)*(133.+160.*self.tight if shared else 19.),
                     np.minimum(forward-.662, 0.)*(220.+360.*self.tight if shared else 25.),
                     outside(roll, -1.60, 1.60)*(24.+77.*self.final+145.*self.tight if shared else 5.),
                     outside(roll+twist, -1.61, 1.61)*(23.+79.*self.final+95.*self.tight if shared else 12.),
                     twist*3.5, outside(twist, -.23, .23)*(29.+32.*self.final+104.*self.tight if shared else 12.)]
            if side not in self.targets['hands']:
                continue
            j = self.mapping[f['joint']]
            center, frame = p[..., j, :], q[..., j, :]
            shaft = er.qrot(frame, Y)
            if shared and side == 'L':
                palm = wrist+er.qrot(q[..., self.mapping[hand], :], self.grip_offset[ids, None])
                local_pos = er.qrot(er.qinv(frame), palm-center)
                axis = er.qrot(q[..., self.mapping[hand], :], self.grip_axis)
                scale = self.targets['contact'][ids, None, None]*self.grip_strength
                slide = local_pos[..., 1:2]
                vals += [local_pos[..., [0, 2]]*scale*21., (axis-shaft)*scale*72.,
                         outside(slide, -14.9, -9.6)*scale*8.,
                         (slide-self.targets['slide'][ids, None, None])*scale*.65]
                continue
            tip = center+er.qrot(frame, f['head'])
            edge = er.qrot(frame, -X)
            sweep = 3.45 if shared else 2.25
            contact = 7.-1.6*self.tight
            if shared and self.targets['brake']:
                sweep, contact = 2.15, 7.+2.*self.tight
            weight = (.12 if shared else .033)+sweep*drive+contact*self.final*at('mark')[..., None]
            vals += [(tip-at('tip'))*weight,
                     (shaft-at('shaft'))*((11. if shared else 3.)+(40. if shared else 22.)*drive),
                     (edge-at('edge'))*((7.5 if shared else 1.85)+(12. if shared else 10.)*drive)]
            if not shared:
                up = er.qrot(er.qinv(frame), Z)
                low = center[..., 2:]+(up@self.targets['hull'].T).min(-1, keepdims=True)
                vals.append(np.minimum(low-self.floor[side][ids, None, None], 0.)*2.)
        if 'spread' in self.targets:
            spread = u.norm(p[..., self.mapping[38], :]-p[..., self.mapping[39], :])
            vals.append(3.5*np.maximum(spread-self.targets['spread'][ids, None], 0.)[..., None])
        if 'entry' in self.targets or 'guard' in self.targets:
            amp = (self.targets['entry']*40. if 'entry' in self.targets else self.targets['guard'])
            amp = amp[ids, None, None]
            for j in z.ARM:
                vals.append(u.qlog(er.qmul(er.qinv(self.initial_pose[ids, None, j]), local(j)))*amp)
        span = u.norm(centers[0]-centers[1])[..., None]
        vals.append(outside(span, 24., 31.4)*3.)
        return np.concatenate(vals, axis=-1)


def make_solver(pos, raw, target):
    shared = target['shared']
    hands = target['hands']
    segments = HILT if shared else (((0., -12., 0.), (0., -3., 0.), 3.05), *axes.SHAPES['Waraxe'][1:])
    grip = u.Grip((-15, -6) if shared else (-12, 12), segments if 'R' in hands else (),
                  None, segments if 'L' in hands and not shared else (), weapon_limb_checks=True)
    n = len(raw)
    body = z.arm_envelope()
    if target['crossing']:
        for side in (-1, 1):
            body.append(u.ellipsoid('hip', 'NPC Pelvis [Pelv]', (side*10., 1., 69.), (6.2, 8.45, 9.)))
            name = 'L' if side < 0 else 'R'
            bone = er.S_NAMES[u.IDX[f'NPC {name} Thigh [{name}Thg]']]
            body.append(u.ellipsoid('upper thigh', bone, (side*9.5, 1.4, 54.), (9.5, 8.5, 14.)))
    solver = ArmFit(pos, raw, raw, grip, np.zeros(n), np.zeros((n, 3)),
                    body, target['profile'], joint_names=[er.S_NAMES[j] for j in z.ARM],
                    clavicle_prior=0.)
    solver.targets = target
    solver.initial_pose = raw.copy()
    # Opposite arms and pommels are independent checks. Hands may touch
    # on a shared hilt. All other nonadjacent limb segments remain active.
    extra = [(i, j+9) for i in range(9) for j in range(9) if not shared or i < 5 or j < 5]
    if shared:
        extra.extend((i, j) for i in [*range(4), *range(9, 13)] for j in (18, 21))
    if not shared:
        for index, side in enumerate('RL' if hands == 'LR' else hands):
            other = 0 if side == 'R' else 9
            extra.extend((i, 18+index*len(segments)+j) for i in range(other, other+9) for j in (0, 1))
    solver.weapon_pairs = np.vstack([solver.weapon_pairs, extra])
    return solver


def entry(x, clip, previous):
    motion, parent = previous
    t = min(parent.times('AttackWinStart', 'AttackWinStartLeft'))
    phase = np.arange(len(x))*clip.dt
    source = np.minimum((phase+t)/parent.dt, len(motion)-1.)
    old = u.interpolate(motion[:, z.ARM], source, True)
    span = min(.40, min(clip.times('HitFrame'))-.15)
    x[:, z.ARM, 4:8] = z.rotation_mix(old, u.unit(x[:, z.ARM, 4:8]),
                                        z.smoothstep((phase-.125)/(span-.125))[:, None])


def fit(name, item, root, fixed=None, verbose=False, previous=None):
    key, hands, paths = item
    shield = name.startswith('W') and 'L' in hands
    clip, x = read(root, paths, shield)
    source = reference(name, key, x, shield)
    if previous is not None:
        entry(x, clip, previous)
    target = targets(name, hands, x, clip, canonical(paths), source)
    if previous is not None:
        target['entry'] = 1.-z.smoothstep((np.arange(len(x))*clip.dt-.115)/.19)
    result = z.solve_arm_chain(x[:, :, :3], u.unit(x[:, :, 4:8]), target,
                               make_solver, fixed=fixed, verbose=verbose)
    if not target['shared'] and z.elbow_overextends(result):
        # A straight limb can be fitted on either side of the bending plane.
        # Retry with a stronger hinge and velocity prior instead of flipping
        # the forearm in place and changing the direction of the weapon.
        target['brake'] = 12500.
        result = z.solve_arm_chain(x[:, :, :3], u.unit(x[:, :, 4:8]), target,
                                   make_solver, fixed=fixed, verbose=verbose)
    if name in ('GHeavy2', 'GHeavy2Charge'):
        # The inside of the biceps grazes the high-weight skin during the
        # low crossover. Swivel about the actual grip, never move the blade.
        phase = (np.arange(len(x))-min(clip.times('HitFrame'))/clip.dt)
        def ease_in_out(rise, high, fall, low):
            return z.smoothstep((phase-rise)/(high-rise))*z.smoothstep((low-phase)/(low-fall))
        z.swivel(x[:, :, :3], result, 'L', 2.8*ease_in_out(-11., -7., -4., -1.), shoulder=True)
        amount = -9.5 if name == 'GHeavy2' else -5.
        z.swivel(x[:, :, :3], result, 'L', amount*ease_in_out(-3.8, 0., 2., 8.))
        z.continuous_twists(result, upper_step=28., forearm_step=30., spread_roll=True)
        result = u.stable_signs(u.unit(result))
    z.check_arm_chain(x[:, :, :3], result, profile=target['profile'], contact=target.get('contact'))
    return result, x, clip, source[-1]


def run(job):
    name, items, root, out, verbose, experimental_sword = job
    if name.startswith('G') and not experimental_sword:
        # A coupled fit can satisfy the joint limits by steering the blade
        # away from the swing. Keep the approved sword files byte-for-byte.
        for move in (name, name+'LandShort', name+'Land'):
            if move in items:
                for rel in items[move][2]:
                    (out/rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(root/rel, out/rel)
        return
    previous = None
    if name == 'GLight4':
        motion, _, parent, _ = fit('GLight3', items['GLight3'], root)
        previous = motion, parent
    fixed = None
    for move in [name, name+'LandShort', name+'Land']:
        if move not in items:
            continue
        solved, x, clip, stats = fit(move, items[move], root, fixed if move.endswith('LandShort') else None, verbose, previous)
        if move == name:
            fixed = solved[-1]
        # The runtime graph overrides Shield. Validate against the stored
        # template and leave the attachment bytes untouched in every file.
        x = rows(clip)
        for rel in items[move][2]:
            z.write(root/rel, out/rel, solved, x, tracks=TRACKS)
        print(move, len(x), 'leg', round(stats['median_deg'], 3), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Pre-fit snapshot, see RETARGET.md')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--only', nargs='+')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--experimental-sword', action='store_true',
                        help='Reproduce the rejected coupled sword fit for comparison only')
    args = parser.parse_args()
    if args.source.resolve() == args.out.resolve() or args.out.resolve().is_relative_to(args.source.resolve()):
        parser.error('Write the candidate to a different root')
    items = inventory(args.source)
    check_templates(args.source, items)
    names = [name for name in items if 'Land' not in name]
    if args.jobs < 1:
        parser.error('Expected at least one worker')
    if args.only:
        if set(args.only)-set(names):
            parser.error('Unknown action')
        names = list(dict.fromkeys(args.only))
    jobs = [(name, items, args.source, args.out, args.verbose, args.experimental_sword) for name in names]
    if args.jobs == 1:
        for j in jobs:
            run(j)
    else:
        with ProcessPoolExecutor(args.jobs) as pool:
            list(pool.map(run, jobs))
