"""Regression tests for the offline auditor. Never load a game process or write HKX."""
import math
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"tools"))

from hkx_audit import classify, jump_check, timeline, validate_transforms
from hkx_motion import angle, apply, contact, contact_times, foot_drift, frame_at, landing_seam, mul, norm, trajectory
from hkx_profiles import ANIM, equipment, OAR
from hkx_reader import Clip, Pack
from hkx_report import compact


IDENTITY = (0., 0., 0., 1.)
ORIGIN = (0., 0., 0.)
SCALE = (1., 1., 1.)


def local(p=ORIGIN, q=IDENTITY):
    return (*p, 0., *q, *SCALE, 0.)


def sample(events):
    clip = SimpleNamespace(unsorted=False, duration=1., events=sorted(events))
    clip.times = lambda *tags: Clip.times(clip, *tags)
    return clip


def swing():
    return [(0., "STB_EC_RootMotion"), (.05, "weaponSwing"), (.09, "preHitFrame"),
            (.1, "Collision_AttackStart"), (.2, "Collision_Add.Node(WEAPON)"),
            (.3, "HitFrame"), (.4, "Collision_Remove.Node(WEAPON)"), (.4, "Collision_AttackEnd"),
            (.5, "AttackWinStart"), (.8, "AttackWinEnd")]


class PairedKatanaTests(unittest.TestCase):
    def test_finisher_wrist_recovery(self):
        clip = Clip((ROOT/"mods/Elden Combat"/OAR/"Kw Katana Paired4"/"DW1HM1HM_PowerAttack.hkx").read_bytes())
        end, = clip.times("Collision_AttackEnd")
        self.assertEqual(round(end/clip.dt), 56)
        # Both wrists settle five samples after contact. Measure the path,
        # since a shaking hand can still finish close to its starting pose.
        parents = {0: -1, 4: 0, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27,
                   29: 28, 38: 29, 30: 26, 31: 30, 32: 31, 39: 32}
        for hand in (38, 39):
            poses = [frame_at(clip, {"parents": parents}, [ORIGIN]*clip.frames, hand, None, i*clip.dt)
                     for i in range(61, clip.frames)]
            travel = [math.dist(a[0], b[0]) for a, b in zip(poses, poses[1:])]
            turn = [angle(a[1], b[1]) for a, b in zip(poses, poses[1:])]
            self.assertLess(sum(turn[:10]), 14, hand)
            self.assertLess(sum(travel[:10]) - math.dist(poses[0][0], poses[10][0]), 1, hand)
            self.assertLess(max(travel), 2.5, hand)

    def test_head_step_in_model_space(self):
        # STB skeleton: root, COM, spine 0/1/2, neck, head. The pelvis is
        # a sibling of spine 0. Check the shipped clips without ER assets.
        for i, limit in enumerate((9, 10, 12, 24), 1):
            path = ROOT/"mods/Elden Combat"/OAR/f"Kw Katana Paired{i}"/"DW1HM1HM_PowerAttack.hkx"
            clip = Clip(path.read_bytes())
            self.assertAlmostEqual(clip.dt, 7/300)
            self.assertEqual(len(clip.times("HitFrame")), 1)
            self.assertEqual(len(clip.times("HitFrame.Left")), 1)
            poses = []
            for frame in range(clip.frames):
                q = IDENTITY
                for bone in (0, 4, 24, 25, 26, 35, 36):
                    q = mul(q, clip.local(frame, bone)[4:8])
                poses.append(norm(q))
            self.assertLess(max(map(angle, poses, poses[1:])), limit, path)


class ShortWeaponTests(unittest.TestCase):
    def test_paired_spine_and_elbow_limits(self):
        root = ROOT/"mods/Elden Combat"/OAR
        spine = {"parents": {0: -1, 4: 0, 24: 4, 25: 24, 26: 25}}
        combo = "DW1HM1HM_PowerAttack.hkx"
        sprint = "1HMLeftHand_AttackForwardSprint.hkx"
        actions = [(f"{cat} Paired{i}", combo) for cat in ("Mace", "Waraxe") for i in (1, 2, 3)]
        actions.extend([("Mace Paired1", sprint), ("Waraxe Paired1", sprint)])
        for folder, name in actions:
            c = Clip((root/folder/name).read_bytes())
            still = [ORIGIN]*c.frames
            axe = folder.startswith("Waraxe")
            for j in range(c.frames):
                chest = frame_at(c, spine, still, 26, None, j*c.dt)
                elevation = apply(chest, (0., 1., 0.))[2]-chest[0][2]
                self.assertLess(elevation, math.sin(math.radians(20 if axe else 14)), (folder, name, j))
                if axe or name == sprint:
                    for bone in (29, 32):
                        # The native elbow folds around -X, moving +Z toward +Y.
                        q = c.local(j, bone)[4:8]
                        x, y, z = apply((ORIGIN, q, SCALE), (0., 0., 1.))
                        self.assertLess(abs(x), .16 if axe else .06, (folder, j, bone))
                        self.assertGreater(y, .10, (folder, j, bone))
                        self.assertGreater(z, math.cos(math.radians(108)), (folder, j, bone))
                        if folder == "Waraxe Paired3" and j == 56:
                            self.assertGreater(z, math.cos(math.radians(22)))

    def test_paired_mace_idle_loop(self):
        path = ROOT/"mods/Elden Combat"/OAR/"Mace Paired Idle"/"dw1hm1hmidle.hkx"
        c = Clip(path.read_bytes())
        self.assertEqual((c.duration, c.frames, c.events), (9., 271, []))
        stride = c.tracks*48
        self.assertEqual(c.pose[:stride], c.pose[-stride:])

    def test_paired_mace_tilt_and_axe_finish(self):
        parents = {0: -1, 4: 0, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27, 29: 28, 38: 29,
                   30: 26, 31: 30, 32: 31, 39: 32, 42: 38, 43: 39}
        # Vanilla DW_ShieldAdjustment supplies the left-hand transform at runtime.
        shield = local((0., -2.43454, 7.15921), (.405542, -.405542, -.578951, -.579558))
        cal = dict(parents=parents, names={k: "Shield" if k == 42 else "" for k in parents})
        root = ROOT/"mods/Elden Combat"/OAR
        def combo(folder):
            return Clip((root/folder/"DW1HM1HM_PowerAttack.hkx").read_bytes())

        def weapon(c, bone, t):
            return frame_at(c, cal, [ORIGIN]*c.frames, bone, shield, t)

        for step, start, end, lateral, elevation in ((2, 20, 34, 20, 65), (2, 65, 86, 23, 45),
                                                      (3, 75, 97, 32, 55)):
            c = combo(f"Mace Paired{step}")
            poses = [weapon(c, 42, j*c.dt) for j in range(start, end+1)]
            self.assertLess(sum(apply(p, (.5, 42., 0.))[0] for p in poses)/len(poses), lateral)
            self.assertLess(max(apply(p, (0., 1., 0.))[2]-p[0][2] for p in poses),
                            math.sin(math.radians(elevation)))

        c = combo("Waraxe Paired3")
        for hand, bone, tag in ((38, 42, "HitFrame.Left"), (39, 43, "HitFrame")):
            for j in range(c.frames):
                x, y = c.local(j, hand)[4:6]
                self.assertGreater(1-2*(x*x+y*y), math.cos(math.radians(40)))
            hit, = c.times(tag)
            blade = (-12., 33., 0.)
            x, y, z = apply(weapon(c, bone, hit), blade)
            self.assertTrue(abs(x) < 31 and y > 67 and 39 < z < 85, (x, y, z))
            points = [apply(weapon(c, bone, j*c.dt), blade) for j in range(76, 102)]
            self.assertGreater(sum(map(math.dist, points, points[1:])), 23 if bone == 42 else 13)

    def test_paired_grip_and_sweep(self):
        parents = {0: -1, 4: 0, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27, 29: 28, 38: 29,
                   30: 26, 31: 30, 32: 31, 39: 32, 42: 38, 43: 39}
        root = ROOT/"mods/Elden Combat"/OAR
        for cat, head in (("Mace", (.5, 42., 0.)), ("Waraxe", (-12., 33., 0.))):
            paths = [root/f"{cat} Paired{i}"/"DW1HM1HM_PowerAttack.hkx" for i in (1, 2, 3)]
            paths.append(root/f"{cat} Paired1"/"1HMLeftHand_AttackForwardSprint.hkx")
            jump = root/f"{cat} Pair Jump"/"TSW"
            paths.extend(jump/f"{name}.hkx" for name in
                         ("JumpAttackLight", "STB_JumpAttackLandLight", "STB_JumpAttackLandLightShort"))
            for path in paths:
                clip = Clip(path.read_bytes())
                still = [ORIGIN]*clip.frames
                def pose(bone, t):
                    return frame_at(clip, {"parents": parents}, still, bone, None, t)
                for bone in (42, 43):
                    grip = clip.local(0, bone)[:8]
                    self.assertTrue(all(clip.local(i, bone)[:8] == grip for i in range(clip.frames)), path)
                errors, warnings, hits = timeline(clip, classify(path))
                self.assertFalse(errors or warnings, path)
                self.assertEqual(len(hits), 0 if classify(path) == "short" else 2)
                for _, side, _, start, end, *_ in hits:
                    weapon = 42 if side == "L" else 43
                    sweep = (apply(pose(weapon, start + (end-start)*i/60), head) for i in range(61))
                    self.assertTrue(any(abs(x) <= 19 and y >= 70 and 34 <= z <= 112
                                        for x, y, z in sweep), (path, side))
                # Check changes in wrist acceleration after the strike, well
                # outside the cutting arc. Include the short landing itself.
                recovery = round(max((h[4] for h in hits), default=0)/clip.dt) + 6
                for hand in (38, 39):
                    points = [pose(hand, i*clip.dt)[0] for i in range(recovery, clip.frames)]
                    for _ in range(3):
                        points = [tuple(y-x for x, y in zip(a, b)) for a, b in zip(points, points[1:])]
                    self.assertLess(max(map(math.dist, points, [ORIGIN]*len(points))), 4.5, (path, hand))


class TimingTests(unittest.TestCase):
    def test_equal_counts_wrong_hand(self):
        c = sample([(t, "HitFrame.Left" if tag == "HitFrame" else tag) for t, tag in swing()])
        errors, _, _ = timeline(c, "ground")
        self.assertIn("hand_count_L", errors)
        self.assertIn("hand_count_R", errors)

    def test_marker_too_late_and_unclosed_window(self):
        errors, _, _ = timeline(sample([(.41 if tag == "HitFrame" else t, tag)
                                        for t, tag in swing()]), "ground")
        self.assertIn("marker_outside_R", errors)
        errors, _, _ = timeline(sample([(t, tag) for t, tag in swing() if "Remove" not in tag]), "ground")
        self.assertIn("missing_close", errors)

    def test_overlap_is_advisory_but_early_cancel_is_not(self):
        c = sample([(.35 if tag == "AttackWinStart" else t, tag) for t, tag in swing()])
        self.assertEqual(timeline(c, "ground")[:2], ([], ["combo_overlaps_collision"]))
        c = sample(swing()+[(.25, "STB_EC_MoveCancel")])
        self.assertIn("exit_before_last_hit", timeline(c, "ground")[0])

    def test_bad_jump_triplet(self):
        def row(kind, path, side):
            return dict(paths=[path+".hkx"], kind=kind, jump_offset=[.6], duration=1., air_hit_end=[.4],
                        contacts=[dict(side=side, marker=.3, start=.2, end=.5)])
        rows = [row("air", "JumpAttackLight", "L"), row("landing", "STB_JumpAttackLandLight", "R"),
                row("short", "STB_JumpAttackLandLightShort", "L")]
        self.assertEqual(set(jump_check(rows, {}, {})[0]["problems"]),
                         {"offset_mismatch", "short_repeats_hit", "timing_diff", "air_hit_end"})
        self.assertEqual(jump_check(rows[:-1], {}, {})[0]["problems"], ["missing_phase"])

    def test_shipped_dual_sprint(self):
        p = ROOT/"mods/Elden Combat"/OAR/"DLC BackhandBlade Pair Sprint/1HM_AttackPowerForwardSprint.hkx"
        clip = Clip(p.read_bytes())
        errors, warnings, hits = timeline(clip, classify(p))
        self.assertEqual((errors, warnings), ([], []))
        self.assertEqual([(h[1], h[2]) for h in hits], [("R", "WEAPON"), ("L", "SHIELD")]*2)
        self.assertEqual(clip.tracks, 99)
        self.assertLess(validate_transforms(clip), .01)

    def test_equipment_and_slot(self):
        p = (OAR/"Pair Jump Waraxe Mace/TSW/JumpAttackLight.hkx").relative_to(ANIM)
        self.assertEqual(equipment(p), ("Waraxe", "Mace"))
        self.assertEqual(classify(Path("STB_JumpAttackLandHeavyShort.hkx")), "short")
        self.assertEqual(classify(Path("1HM_AttackRightIntro.hkx")), "intro")

    def test_corruption(self):
        with self.assertRaises(ValueError):
            Pack(b"not an HKX")
        with self.assertRaisesRegex(ValueError, "nonfinite"):
            validate_transforms(SimpleNamespace(pose=struct.pack("<12f", *local((math.nan, 0., 0.)))))

    def test_cannot_compare_different_mo2_settings(self):
        a = dict(profile="STB", inputs={}, calibration={}, configs={"a": 1})
        with self.assertRaisesRegex(ValueError, "comparison"):
            compact(a, dict(a, configs={}))


class MotionTests(unittest.TestCase):
    def test_shortest_arc_and_attachment(self):
        cal = dict(names=["Root", "Shield"], parents=[-1, 0])
        clip = SimpleNamespace(frames=2, dt=1., local=lambda f, i: local(q=(0., 0., 0., (-1.)**f)))
        adj = local((0., 3., 0.), (0., 0., 1., 0.))
        frame = frame_at(clip, cal, [ORIGIN, (0., 10., 0.)], 1, adj, .5)
        self.assertEqual(apply(frame, (0., 10., 0.)), (0., -2., 0.))

    def test_rotation_before_composition(self):
        cal = dict(names=["Root", "Weapon"], parents=[-1, 0])
        clip = SimpleNamespace(frames=2, dt=1., local=lambda f, i:
                               local((0., 10., 0.)) if i else local(q=(0., 0., f, 1.-f)))
        pos = frame_at(clip, cal, [ORIGIN]*2, 1, None, .5)[0]
        self.assertAlmostEqual(pos[0], -10.)
        self.assertAlmostEqual(pos[1], 0.)

    def test_motion_two_formats(self):
        for tag in ("animmotion 6 8 0", "STB_JumpMotion:6 8"):
            c = SimpleNamespace(frames=3, dt=.5, events=[(0., "animmotion 0 0 0"), (1., tag)])
            self.assertEqual(trajectory(c)[0][1], (3., 4., 0.))

    def test_subframe_windows_and_height(self):
        window = (.2001, .2002, .2003)
        times = contact_times(window, (.2, .201), 120)
        self.assertTrue(set(window).issubset(times))
        def probe(x, z):
            frames = [(t, ((x, 0., z), IDENTITY, SCALE)) for t in times]
            return contact(frames, [(0., 6., 0.), (0., 80., 0.)], ORIGIN, window)
        self.assertEqual(probe(0., 80.)["front"], 102.)
        self.assertEqual(probe(20., 80.)["result"], "edge")
        self.assertEqual(probe(32., 80.)["result"], "side_only")
        high = probe(0., 150.)
        self.assertEqual(high["result"], "no_sector")
        self.assertGreater(high["clearance"], 0.)
        self.assertLess(high["tall_clearance"], 0.)

    def test_jump_seam_uses_terminal_pose_and_ignores_quaternion_sign(self):
        cal = dict(names=["NPC L Hand [LHnd]", "NPC R Hand [RHnd]", "NPC Head [Head]", "Weapon"],
                   parents=[-1]*4, model={"Sword": [(0., 40., 0.)]})
        def make(fn):
            return SimpleNamespace(frames=2, tracks=4, dt=1., duration=1., local=fn)
        air = make(lambda f, i: local(q=(0., 0., 0., -1.)))
        rest = make(lambda f, i: local())
        self.assertEqual(landing_seam(air, rest, cal, "Sword", .65)["angle"], 0.)
        turn = make(lambda f, i: local(q=(0., 0., 1., 0.)) if i == 3 and f == 0 else local())
        result = landing_seam(air, turn, cal, "Sword", .65)
        self.assertEqual((result["bone"], result["angle"], result["end"]["tip"]), ("Weapon", 180., 80.))

    def test_foot_requires_toe_and_stops_at_cancel(self):
        c = SimpleNamespace(frames=10, dt=1/60)
        world = {}
        for side in "LR":
            for name in (f"NPC {side} Foot [{side}ft ]", f"NPC {side} Toe0 [{side}Toe]"):
                world[name] = [((i*6., 0., 0.), IDENTITY, SCALE) for i in range(c.frames)]
        self.assertEqual(foot_drift(c, world, .2)["units"], 54.)
        self.assertIsNone(foot_drift(c, world, .1))
        for side in "LR":
            world[f"NPC {side} Toe0 [{side}Toe]"][4] = ((24., 0., 12.), IDENTITY, SCALE)
        self.assertIsNone(foot_drift(c, world, .2))


if __name__ == "__main__":
    unittest.main()
