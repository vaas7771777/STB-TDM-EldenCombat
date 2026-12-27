"""Read-only comparison of Greatsword candidates with ER, Tarnished and two STB releases.

Run with Blender's Python in STB-Tools. Pass the mod root, not the OAR folder.
Example: retarget_compare.py --candidate build/fit --out build/report.json
Use --action Light1 Light2 for a partial build containing complete variant groups.
Geometry and animation-graph checks are separate from these numerical probes.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

import numpy as np

import hkx_audit as audit
import hkx_profiles as profiles
from hkx_reader import Clip, Pack
import retarget_reference as reference
from universal_retarget_stb import EDIT, EC, ER, PROFILES, a, groups, u


ROOT = Path(__file__).resolve().parents[1]
BASE = '9a554aae297dd1db3f0dd296da09b6ff6576871a'
BACKUP = ROOT.parent/'.claude/backups/2026-12-27_EldenGreatswordArms'
CATEGORY = 'Greatsword'
IRON = Path('meshes/weapons/iron/IronClaymore.nif')


def git_show(item, parent=False):
    return subprocess.check_output(['git', '-c', 'safe.directory='+ROOT.as_posix(),
                                    '-C', str(ROOT), 'show', BASE+('^' if parent else '')+':'+item])


def manifest(parent=False):
    return {line.split('  ', 1)[1]: line[:64] for line in git_show('SHA256SUMS', parent).decode().splitlines()}


def digest(data):
    return sha256(data).hexdigest()


class Historical:
    """Read the fixed comparison release even after the working tree has changed."""

    def __init__(self, rel, expected):
        self.item = 'mods/Elden Combat/'+rel.as_posix()
        self.data = (ROOT/self.item).read_bytes() if (ROOT/self.item).is_file() else b''
        if digest(self.data) != expected:
            self.data = git_show(self.item)
        if digest(self.data) != expected:
            raise ValueError(f'Unexpected historical SHA-256 for {rel}')

    def __str__(self):
        return BASE+':'+self.item

    def read_bytes(self):
        return self.data


def verify_variant(old, new, canonical, rel):
    """Only allow edited rotations. This covers legs, motion, events and HKX metadata."""
    c = Clip(new)
    pack = Pack(old)
    offset, count = pack.array(pack.one('hkaInterleavedUncompressedAnimation')+56, 48)
    end = offset+count*48
    if (c.tracks != 99 or count != c.frames*c.tracks or old[:offset] != new[:offset]
            or old[end:] != new[end:] or c.events != Clip(old).events):
        raise ValueError(f'Binding, timeline or metadata changed: {rel}')
    x = np.frombuffer(c.pose, '<f4').reshape(c.frames, c.tracks, 12)
    original = np.frombuffer(old, '<f4', count*12, offset).reshape(x.shape)
    keep = np.ones(x.shape[1:], bool)
    keep[EDIT, 4:8] = False
    if original[:, keep].tobytes() != x[:, keep].tobytes():
        raise ValueError(f'Unexpected track changes: {rel}')
    if not np.isfinite(x).all() or not np.allclose(u.norm(x[:, :, 4:8]), 1., atol=.001):
        raise ValueError(f'Invalid transform: {rel}')
    expected = canonical[:1] if rel.stem.endswith('Intro') else canonical
    if len(expected) not in (1, c.frames):
        raise ValueError(f'Variant length changed: {rel}')
    delta = ER.qmul(ER.qinv(u.unit(expected)), u.unit(x[:, EDIT, 4:8].astype(float)))
    return float(ER.angle(delta).max())


def rust_clips(path):
    source = path.read_text(encoding='utf-8')
    data = {}
    for action, kind, key in re.findall(
            r'\(2,\s*true,\s*(\w+)\)\s*=>\s*(AirAttackDef|ActionDef)\s*\{[^}]*?source:\s*"(\w+)"', source):
        if kind == 'AirAttackDef':
            action = {'false': 'JumpLight', 'true': 'JumpHeavy'}[action]
        if action in data:
            raise ValueError('Ambiguous Rust action '+action)
        data[action] = key
    return data


def grip_mask(item, joints, clips):
    """Full contact only. Use Bevy finger positions and calibrated ER weapon axes.

    Require <=6 transverse units and >=6 units behind the dominant hand.
    Exclude a two-source-frame margin at release and regrip, independent of how
    successfully the candidate followed the handle. One sample per HKX half-key.
    """
    _, xyz = clips[item['source']]
    _, rot = ER.er_globals(item['source'], item['source_frames'])
    samples = np.arange(2*item['clip_frames']-1)*.5
    times = np.clip(samples/2 + item['alignment']['offset_30fps'], 0, len(xyz)-1)
    def palm(side):
        return .5*(xyz[:, joints.index(side+'_Finger2')]+xyz[:, joints.index(side+'_Finger22')])
    axis = u.interpolate(rot[:, ER.E_IDX['R_Weapon']], times, True)
    span = ER.qrot(ER.qinv(axis), u.interpolate(palm('L')-palm('R'), times))*u.legacy.cal['motion_scale']
    held = (u.norm(span[:, :2]) <= 6) & (span[:, 2] <= -6)
    window = np.lib.stride_tricks.sliding_window_view(np.pad(held, 8, mode='edge'), 17)
    return samples[window.all(axis=1)]


def grip(c, samples, profile):
    if not len(samples):
        raise ValueError('No reliable grip samples')
    x = np.frombuffer(c.pose, '<f4').reshape(c.frames, c.tracks, 12).astype(float)
    p, q = ER.fk(ER.S_PARENTS, u.interpolate(x[:, :, :3], samples),
                 u.interpolate(x[:, :, 4:8], samples, True))
    h, w = u.ARMS['L'][-1], u.WEAPON
    palm = p[:, h]+ER.qrot(q[:, h], np.array(profile['center_in_hand']))
    local = ER.qrot(ER.qinv(q[:, w]), palm-p[:, w])
    axis = ER.qrot(ER.qmul(ER.qinv(q[:, w]), q[:, h]), np.array(profile['axis_in_hand']))
    transverse = u.norm(local[:, [0, 2]])
    angle = np.degrees(np.arccos(np.clip(axis[:, 1], -1, 1)))
    axial = np.abs(local[:, 1]-np.clip(local[:, 1], *a.LIMITS[CATEGORY]))

    def stats(x):
        return dict(max=float(x.max()), at_key=float(samples[x.argmax()]), p95=float(np.percentile(x, 95)))
    return dict(samples=len(samples), transverse=stats(transverse), axis_deg=stats(angle),
                outside_handle=stats(axial))


def contact(raw, rel, cal, rate):
    row = audit.analyze(raw, rel.relative_to(profiles.ANIM), cal, rate)
    if row['errors']:
        raise ValueError(f"{rel}: {row['errors']}")
    return [dict(time=x['marker'], steel=[x['result'], x['front'], x['clearance']],
                 iron=x['variants']['iron'][:2]+[x['variants']['iron'][3]]) for x in row['contacts']]


def compare(args):
    groups_by_action = groups(CATEGORY)
    names = {action.name for action in groups_by_action}
    selected = set(args.action or names)
    if not selected <= names or not selected:
        raise ValueError(f'Unknown Greatsword actions: {selected-names}')
    inventory = json.loads((args.before/'verified.json').read_text(encoding='utf-8'))
    before_manifest, master_manifest = manifest(parent=True), manifest()
    paths = {p.as_posix() for group in groups_by_action.values() for p in group}
    if set(inventory) != paths or len(names) != 16:
        raise ValueError('Profile and pre-release inventory disagree')
    roots = profiles.sources(u.MODS.parent, 'STB')
    cal = profiles.calibrate(u.MODS.parent, roots, ROOT.parent/'stb-claude-kit/game/.claude/tools')
    if list(ER.S_NAMES) != list(cal['names']) or list(ER.S_PARENTS) != list(cal['parents']):
        raise ValueError('Profile skeleton differs from the ER calibration')
    iron = profiles.winner(roots, IRON)
    cal['variants'][CATEGORY] = {'iron': profiles.probes(CATEGORY, profiles.mesh_points(iron))}
    grip_cal = json.loads(PROFILES.read_text(encoding='utf-8'))[CATEGORY]
    archive = Path(ER.SANDBOX)/'assets/player_anims.bin'
    rust = archive.parents[1]/'src/sim/extracted.rs'
    rust_map = rust_clips(rust)
    joints, clips = reference.baked(archive)
    out = dict(master=BASE, before=str(args.before), candidate=str(args.candidate), rate=args.rate,
               bevy_sha256=digest(archive.read_bytes()), rust_sha256=digest(rust.read_bytes()),
               iron_sha256=digest(iron.read_bytes()), steel_sha256=cal['sources'][
                   'meshes/'+profiles.MESHES[CATEGORY]][1], joints=len(joints),
               contact_columns=['result', 'front', 'clearance'], actions={}, files={}, warnings=[])
    for action, variants in groups_by_action.items():
        name = action.name
        if name not in selected:
            continue
        if rust_map.get(name) != action.source:
            raise ValueError(f'{name} does not match Rust ActionDef/AirAttackDef')
        preferred = '2HM_AttackRight' if name in ('Light1', 'Light3') else '2HM_AttackLeft'
        rel = min((p for p in variants if not p.stem.endswith('Intro')),
                  key=lambda p: (p.stem != preferred, len(p.name), p.name))
        master = Historical(rel, inventory[rel.as_posix()]['output'])
        files = {'active': master, 'before': args.before/rel, 'candidate': args.candidate/rel}
        # "active" in reference.compare is the fixed baseline, not a mutable MO2 path.
        item = reference.compare(action, rel, files, joints, clips)
        samples = grip_mask(item, joints, clips)
        data = dict(source=action.source, source_sha256=item['source_sha256'], alignment=item['alignment'],
                    bevy_max_delta_m=item['bevy_max_delta_m'], relative=rel.as_posix(), variants=len(variants))
        raw = files['candidate'].read_bytes()
        canonical = np.frombuffer(Clip(raw).pose, '<f4').reshape(-1, 99, 12)[:, EDIT, 4:8].astype(float)
        for p in variants:
            path = p.as_posix()
            rec = inventory[path]
            old = (args.before/p).read_bytes()
            new = (args.candidate/p).read_bytes()
            key = 'mods/Elden Combat/'+path
            if (rec['input'] != digest(old) or rec['input'] != before_manifest[key]
                    or rec['output'] != master_manifest[key] or rec['action'] != name):
                raise ValueError(f'Backup or release SHA-256 mismatch: {path}')
            delta = verify_variant(old, new, canonical, p)
            out['files'][path] = dict(before=rec['input'], master=rec['output'], candidate=digest(new),
                                      variant_deg=delta, action=name)
            if delta > .001:
                out['warnings'].append(f'{name}: directional pose differs by {delta:.4f} deg in {p.name}')
        for label, file in files.items():
            raw = file.read_bytes()
            directions = item['files'][label]['calibrated_error_deg']['blade_direction']
            result = dict(blade_deg=directions, grip=grip(Clip(raw), samples, grip_cal),
                          contacts=contact(raw, rel, cal, args.rate))
            if len(result['contacts']) != len(directions['hits']):
                raise ValueError(f'{name}: hit count mismatch')
            data['master' if label == 'active' else label] = result
        for i, current in enumerate(data['candidate']['contacts']):
            current['delta_front'] = {
                label: {s: current[s][1]-data[label]['contacts'][i][s][1] for s in ('iron', 'steel')}
                for label in ('before', 'master')}
            for model in ('iron', 'steel'):
                if current[model][0] != 'front':
                    out['warnings'].append(f'{name} #{i+1}: {model} {current[model][0]}')
                delta = current['delta_front']['master'][model]
                if args.max_reach_change is not None and abs(delta) > args.max_reach_change:
                    out['warnings'].append(f'{name} #{i+1}: {model} front reach changed by {delta:.2f}')
        candidate = data['candidate']
        for field, value, limit in (
                ('hit direction', max(candidate['blade_deg']['hits'], default=0), args.max_hit_deg),
                ('grip axis', candidate['grip']['axis_deg']['max'], args.max_grip_deg),
                ('transverse offset', candidate['grip']['transverse']['max'], args.max_offset)):
            if limit is not None and value > limit:
                out['warnings'].append(f'{name}: {field} {value:.3f} > {limit:g}')
        out['actions'][name] = data
        print(name, len(variants), 'files, max hit angle',
              round(max(data['candidate']['blade_deg']['hits'], default=0), 3),
              'held samples', len(samples), flush=True)
    records = list(out['actions'].values())
    summary = dict(files=len(out['files']), changed_from_master=sum(
        info['candidate'] != info['master'] for info in out['files'].values()),
        bevy_max_delta_m=max(row['bevy_max_delta_m'] for row in records))
    summary['max_abs_front_change'] = {
        label: {model: max((abs(hit['delta_front'][label][model]) for row in records
                            for hit in row['candidate']['contacts']), default=None)
                for model in ('iron', 'steel')} for label in ('before', 'master')}
    for label in ('before', 'master', 'candidate'):
        checks = [row[label] for row in records]
        summary[label] = dict(
            hits=sum(len(row['contacts']) for row in checks),
            front_both=sum(hit['iron'][0] == hit['steel'][0] == 'front'
                           for row in checks for hit in row['contacts']),
            max_hit_deg=max((angle for row in checks for angle in row['blade_deg']['hits']), default=None),
            grip_samples=sum(row['grip']['samples'] for row in checks),
            **{metric: max(row['grip'][metric]['max'] for row in checks)
               for metric in ('transverse', 'axis_deg', 'outside_handle')})
    out['summary'] = summary
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, allow_nan=False), encoding='utf-8')
    print(json.dumps(summary, indent=2))
    if out['warnings']:
        raise ValueError(f"Review {len(out['warnings'])} warnings in {args.out}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, default=EC)
    parser.add_argument('--before', type=Path, default=BACKUP)
    parser.add_argument('--action', nargs='+')
    parser.add_argument('--rate', type=int, default=240)
    parser.add_argument('--max-hit-deg', type=float, help='Maximum blade deviation from ER at HitFrame')
    parser.add_argument('--max-grip-deg', type=float, help='Maximum supporting hand axis error during grip')
    parser.add_argument('--max-offset', type=float, help='Maximum transverse grip error in Skyrim units')
    parser.add_argument('--max-reach-change', type=float, help='Maximum absolute change from 9a554aa in Skyrim units')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    if args.rate <= 0:
        parser.error('rate must be positive')
    compare(args)
