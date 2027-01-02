"""Numerical and workspace regression tests for geometric arm transfer."""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import rig_calibration as rig
import rig_audit as audit
import retarget_arm_chain as fit
import universal_retarget_stb as z
from universal_retarget_stb import ER, u

MOD = ROOT/'mods/Elden Combat'


class RigCalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = rig.calibrate()
        cls.item = fit.inventory(MOD)['GLight2']
        key, hands, paths = cls.item
        cls.clip, cls.x = fit.read(MOD, paths, False)
        cls.pos, cls.raw = cls.x[:, :, :3], u.unit(cls.x[:, :, 4:8])
        cls.source = fit.reference('GLight2', key, cls.x, False)

    def test_paired_bases_are_proper_rotations(self):
        for side in 'LR':
            src, dst = self.c.src.arm_frames(side), self.c.dst.arm_frames(side)
            for a, b, q in zip(src, dst, self.c.offsets[side]):
                self.assertAlmostEqual(np.linalg.det(a), 1.)
                self.assertAlmostEqual(np.linalg.det(b), 1.)
                np.testing.assert_allclose(ER.qrot(q, b.T), a.T, atol=1e-10)
            # Zero and collinear finger markers cannot define a palm.
            with self.assertRaises(ValueError):
                rig.frame(np.zeros(3), np.ones(3))
            with self.assertRaises(ValueError):
                rig.frame(np.ones(3), np.ones(3))

    def test_neutral_collar_and_signed_elbow(self):
        rest = u.unit(ER.S_REF[None, :, 4:8])
        src = self.c.src
        out = self.c.local(ER.S_REF[None, :, :3], rest, (src.p[None], src.q[None]))
        for side in 'LR':
            clav, _, fore, _ = u.ARMS[side]
            np.testing.assert_allclose(audit.turn(out[:, clav], rest[:, clav]), 0., atol=1.e-5)
            self.assertGreater(ER.qrot(out[0, fore], np.array([0., 0., 1.]))[1], 0.)

    def test_chest_space_ignores_actor_turn_and_root_translation(self):
        rot = self.raw.copy()
        rot[:, rig.SPINE] = ER.qmul(u.qexp(np.array([.3, .7, -.52])), rot[:, rig.SPINE])
        pos = self.pos.copy()
        pos[:, 0] += [15., 3., 40.]
        for side in 'LR':
            arm = u.ARMS[side]
            actual = z.arm_path(pos, rot, side)
            np.testing.assert_allclose(actual, z.arm_path(self.pos, self.raw, side), atol=1.e-8)
            p, q = ER.fk(ER.S_PARENTS, pos, rot)
            chest = ER.qmul(u.unit(u.REF_ROT[rig.SPINE]), ER.qinv(q[:, rig.SPINE]))
            expected = ER.qrot(chest[:, None], p[:, arm[1:]]-p[:, arm[0], None])
            np.testing.assert_allclose(actual, expected, atol=1.e-7)

    def test_motion_prior_does_not_jump_when_roll_crosses_pi(self):
        n = len(self.raw)
        guide = self.raw[:, z.ARM]
        delta = np.zeros((n, len(z.ARM), 3))
        delta[:, 1, 2] = np.linspace(2.9, 3.4, n)
        trial = ER.qmul(guide, u.qexp(delta))
        trial[1::2] *= -1.
        samples = np.stack([trial, -trial], axis=1)
        error = z.arm_motion_residual(self.pos, samples, guide)
        np.testing.assert_allclose(error[:, 0], error[:, 1], atol=1.e-8)
        self.assertLess(abs(np.diff(error[:, 0, :32], axis=0)).max(), .01)

    def test_grip_is_separate_from_free_motion(self):
        _, hands, paths = self.item
        goals = fit.targets('GLight2', hands, self.x, self.clip, fit.canonical(paths),
                            self.source, rig=self.c)
        self.assertTrue(goals['fixed_weapon'])
        guide = self.c.local(self.pos, self.raw, self.source, shoulder='bounded', stride=2)
        np.testing.assert_allclose(goals['motion_reference'], guide[:, z.ARM], atol=1.e-8)
        left = self.raw.copy()
        left[:, u.ARMS['L']] = guide[:, u.ARMS['L']]
        self.assertEqual(audit.locked_error(self.pos, self.raw, left), 4*len(left)-3)
        p, q = ER.fk(ER.S_PARENTS, self.pos, left)
        grip = audit.grip(p, q, goals['profile'], np.ones(len(left), dtype=bool))
        self.assertGreater(grip['min_turn_deg'][43], 28.)
        self.assertLess(grip['min_turn_deg'][43], 30.)
        bound = audit.fixed_axis_bound(q[:, u.ARMS['L'][-1]],
                                      ER.qrot(q[:, u.WEAPON], np.array([0., 1., 0.])),
                                      goals['contact'] > .99)
        self.assertGreater(bound['lower_bound_deg'], 22.)
        self.assertLess(bound['lower_bound_deg'], 23.)
        self.assertTrue(all(i % 2 == 0 for i in bound['keys']))
        left[32, u.ARMS['R'][0]] *= -1.
        with self.assertRaises(ValueError):
            audit.locked_error(self.pos, self.raw, left)

    def test_native_clock_and_unrelated_tracks(self):
        out = self.c.local(self.pos, self.raw, self.source, shoulder='bounded', stride=2)
        leave = [i for i in range(len(ER.S_NAMES)) if i not in z.ARM]
        np.testing.assert_array_equal(out[:, leave], self.raw[:, leave])
        with self.assertRaises(ValueError):
            self.c.local(self.pos[:-1], self.raw[:-1], self.source, stride=2)
        with self.assertRaises(ValueError):
            self.c.local(self.pos, self.raw, self.source, shoulder='unverified')
        z.check_shoulders(self.pos, out)

    def test_equal_distance_in_wrong_direction_fails(self):
        source = [[0., 4., 1.], [1., 2., 3.]]
        tracks = {name: dict(elbow_delta_4keys=source) for name in ('bounded', 'template', 'fitted')}
        row = dict(left_arm=tracks, arm_check='pass')
        row['travel_check'] = audit.travel_check(row)
        self.assertEqual(audit.rejected({'test': row}), [])
        tracks['fitted']['elbow_delta_4keys'] = [[0., -4., -1.], source[1]]
        row['travel_check'] = audit.travel_check(row)
        self.assertEqual(audit.rejected({'test': row}), ['test'])
        self.assertEqual(row['travel_check']['fitted']['start'], 0)

    def test_constant_grip_bound_ignores_free_and_interpolated_samples(self):
        wrist = np.tile([0., 0., 0., 1.], (5, 1))
        shaft = np.array([[1., 0., 0.], [-1., 0., 0.], [0., 1., 0.],
                          [0., 0., 1.], [-1., 0., 0.]])
        held = np.array([True, True, True, True, False])
        bound = audit.fixed_axis_bound(wrist, shaft, held)
        self.assertAlmostEqual(bound['lower_bound_deg'], 45.)
        self.assertEqual(bound['keys'], [0, 2])
        self.assertIsNone(audit.fixed_axis_bound(wrist, shaft, ~held))

    def test_fixed_hilt_solver_checks_all_quarter_keys(self):
        _, hands, paths = self.item
        goals = fit.targets('GLight2', hands, self.x, self.clip, fit.canonical(paths),
                            self.source, rig=self.c)
        candidate = z.solve_arm_chain(self.pos, self.raw.copy(), goals, fit.make_solver)
        self.assertEqual(audit.locked_error(self.pos, self.raw, candidate), 4*len(candidate)-3)
        self.assertFalse(np.array_equal(candidate[:, u.ARMS['L']], self.raw[:, u.ARMS['L']]))

    def test_merged_rig_and_entire_reference_set(self):
        data = audit.skeletons('STB')
        for sex in ('male', 'female'):
            self.assertEqual(data[sex]['matched'], len(ER.S_NAMES))
            for side in 'LR':
                self.assertLess(data[sex]['visible_rig'][side]['max_arm_translation_delta'], .001)
        report = audit.audit(MOD)
        self.assertEqual(len(report['actions']), 47)
        for name, row in report['actions'].items():
            stats = row['stages']['bounded']
            with self.subTest(action=name):
                self.assertEqual(row['alignment']['offset_30fps'], 0.)
                self.assertLess(row['alignment']['bevy_max_m'], 1.e-5)
                self.assertLess(row['alignment']['bevy_axes_max_deg'], .001)
                for k in ('upper_deg', 'forearm_deg', 'hand_deg', 'flex_error_deg'):
                    self.assertLess(stats[k]['max'], .002)
                self.assertLess(stats['hinge_deg']['max'], .01)
                self.assertLess(stats['elbow_travel_error']['max'], .005)
                self.assertLess(stats['shoulder_deg']['max'], 52.)


if __name__ == '__main__':
    unittest.main()
