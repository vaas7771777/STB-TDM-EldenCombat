"""Regression checks for the shipped greatsword set. Standard Python, no Blender required."""
from pathlib import Path
import math
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from hkx_reader import Clip
from hkx_profiles import OAR
from hkx_audit import classify, timeline
from hkx_motion import angle, apply, norm

ARMS = (27, 28, 29, 30, 31, 32, 38, 39)
TWISTS = tuple(range(52, 60))
UPPER = (24, 25, 26, 35, 36) + ARMS + TWISTS + tuple(range(67, 97))

# Local bind rotations from the calibrated STB skeleton. Keep this regression
# independent of Blender, the ER source files and the optimiser itself.
REST = {27: norm((.062893, -.80398767, .27947855, .52109503)),
        30: norm((.06288788, .80398784, -.27947627, .52109661))}
CHEST = ((0., -5.931821, 91.248853), norm((-.06695715, 0., -.00000131, .99775584)), (1.,)*3)


def key(clip, frame, bone):
    return norm(clip.local(frame, bone)[4:8])


def shoulders(clip, frame, name):
    points = []
    angles = []
    for bone, rest in REST.items():
        local = clip.local(frame, bone)
        rotation = norm(local[4:8])
        joint = apply((local[:3], rotation, (1.,)*3), clip.local(frame, bone+1)[:3])
        point = apply(CHEST, joint)
        degrees = angle(rotation, rest)
        if degrees > 52 or point[1] > 7 or point[2] > 115:
            raise ValueError(f'{name} frame {frame}, clavicle {bone}: {degrees:.2f} degrees at {point}')
        points.append(point)
        angles.append(degrees)
    if not 23 <= math.dist(*points) <= 32:
        raise ValueError(f'{name} frame {frame}: shoulder span outside STB limits')
    return max(angles)


def action(path):
    if path.parent.name == 'TSW' or 'Sprint' in path.name:
        return path.stem
    suffix = path.parent.name.removeprefix('Greatsword').strip()
    return suffix or ('Heavy1' if 'Power' in path.name else 'Light1')


def check(folder):
    groups = {}
    files = sorted((folder/OAR).glob('Greatsword*/**/*.hkx'))
    if len(files) != 172:
        raise ValueError(f'Incomplete set: {len(files)} files')
    for file in files:
        clip = Clip(file.read_bytes())
        errors, _, _ = timeline(clip, classify(file))
        if clip.tracks != 99 or errors:
            raise ValueError((file, errors))
        groups.setdefault(action(file), []).append((file, clip))
    if len(groups) != 16:
        raise ValueError('Expected 16 actions')
    peak = 0.
    clavicle = 0.
    for name, items in groups.items():
        base = next(clip for file, clip in items if not file.stem.endswith('Intro'))
        clavicle = max(clavicle, max(shoulders(base, i, name) for i in range(base.frames)))
        for i in range(1, base.frames):
            for j in ARMS + TWISTS + (24, 25, 26):
                degrees = angle(key(base, i-1, j), key(base, i, j))
                if degrees > 22:
                    raise ValueError(f'{name} frame {i}, track {j}: {degrees:.2f} degree step')
                peak = max(peak, degrees)
        for file, clip in items:
            hold = file.stem.endswith('Intro')
            if not hold and clip.frames != base.frames:
                raise ValueError(f'Variant length changed: {file}')
            for i in range(clip.frames):
                for j in UPPER:
                    if angle(key(base, 0 if hold else i, j), key(clip, i, j)) > .001:
                        raise ValueError(f'Directional mismatch: {file}, frame {i}, track {j}')
    for kind in ('Light', 'Heavy'):
        air = groups['JumpAttack'+kind][0][1]
        short = groups['STB_JumpAttackLand'+kind+'Short'][0][1]
        for j in range(99):
            delta = angle(key(air, air.frames-1, j), key(short, 0, j))
            gap = math.dist(air.local(air.frames-1, j)[:3], short.local(0, j)[:3])
            if delta > .001 or gap > .001:
                raise ValueError(f'{kind} landing, track {j}: {delta:.5f} degrees, {gap:.5f} units')
    print(f'{len(files)} files, {len(groups)} actions, two landing seams, peak step {peak:.2f} degrees, '
          f'peak clavicle angle {clavicle:.2f} degrees')


if __name__ == '__main__':
    check(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT/'mods/Elden Combat')
