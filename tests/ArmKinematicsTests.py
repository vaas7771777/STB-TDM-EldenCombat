"""Geometry checks. Use Blender Python with NumPy, no game inputs needed."""
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
from arm_kinematics import measure, shoulder_motion


class KinematicsTests(unittest.TestCase):
    def pose(self, side='R', lateral=0., roll=0., grip=75., straight=False, transform=None):
        # Forearm forward along Y. Flexion plane YZ with a neutral raised thumb.
        y = np.array([0., 1., 0.])
        z = np.array([0., 0., 1.])
        x = np.array([1., 0., 0.]) * (1 if side == 'L' else -1)
        alpha, beta, gamma = np.radians([lateral, roll, grip])
        thumb = z*np.cos(beta)+x*np.sin(beta)
        hand = y*np.cos(alpha)+thumb*np.sin(alpha)
        across = thumb*np.cos(alpha)-y*np.sin(alpha)
        shaft = hand*np.cos(gamma)+across*np.sin(gamma)
        points = np.array([-y if straight else z, y*0, y, y+hand+across*.4,
                           y+hand, y+hand-across*.4])
        if transform is not None:
            points = points@transform*5.7+[3., -9., 7.]
            shaft = shaft@transform
        return measure(*(p[None] for p in points), shaft[None], side)

    def test_sides_and_coupling(self):
        for side in 'LR':
            for tilt in (0., -37., 42.):
                m = self.pose(side, lateral=tilt, roll=61.)
                for name, value in dict(elbow=90., radial=tilt, dorsal=0., bend=abs(tilt),
                                        hand_shaft=75., forearm_shaft=75.+tilt,
                                        bend_floor=abs(tilt), roll_proxy=61.).items():
                    self.assertAlmostEqual(m[name][0], value, places=5, msg=name)

    def test_grip_bound_and_rigid_motion(self):
        a = self.pose(lateral=-74., roll=-80.)
        b = self.pose(lateral=-74., roll=-80., transform=np.eye(3)[[1, 2, 0]])
        for key in a:
            np.testing.assert_allclose(a[key], b[key], atol=1e-6)
        self.assertAlmostEqual(a['forearm_shaft'][0], 1.)
        self.assertAlmostEqual(a['bend_floor'][0], 74.)

    def test_straight_arm_has_no_elbow_plane(self):
        m = self.pose(straight=True, lateral=12.)
        self.assertTrue(np.isnan(m['roll_proxy'][0]))
        self.assertAlmostEqual(m['radial'][0], 12.)

    def test_backward_motion_is_relative_to_torso(self):
        x, y, z = np.eye(3)
        for right, forward in ((x, y), (y, -x)):
            m = shoulder_motion(right, right-forward-z, -right, right, -z, z)
            self.assertAlmostEqual(m['upper_back'], 45.)
            self.assertAlmostEqual(m['upper_elevation'], -45.)

    def test_degenerate_landmarks_rejected(self):
        with self.assertRaises(ValueError):
            measure(*([np.zeros((2, 3))]*7), 'R')


if __name__ == '__main__':
    unittest.main()
