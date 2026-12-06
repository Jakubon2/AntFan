"""Rozjetí: ventilátor na začátku jízdy stojí, dokud výkon a tep nedosáhnou minima."""
import unittest

from antfan.controller import ControlConfig, Controller


def run(c, t0, t1, power=None, hr=None):
    t = t0
    while t <= t1:
        if power is not None:
            c.feed("power", power, 80, now=t)
        if hr is not None:
            c.feed("hr", hr, now=t)
        lvl = c.tick(now=t)
        t += 0.25
    return lvl


def cfg(**kw):
    c = ControlConfig(threshold_mode="absolute", power_thresholds=[60, 160, 240],
                      hr_thresholds=[100, 135, 155], cooldown_s=0, start_min_power=50, start_min_hr=110)
    for k, v in kw.items():
        setattr(c, k, v)
    return c


class Gate(unittest.TestCase):
    def test_resting_hr_does_not_start_fan(self):
        c = Controller(cfg(source_mode="max"), 3)
        c.expect_power = c.expect_hr = True
        self.assertEqual(run(c, 0, 20, hr=120), 0)  # tep nad 1. prahem, výkon chybí
        self.assertIn("rozjetí", c.reason)

    def test_needs_both_power_and_hr(self):
        c = Controller(cfg(source_mode="max"), 3)
        c.expect_power = c.expect_hr = True
        self.assertEqual(run(c, 0, 20, power=100, hr=100), 0)   # tep pod 110
        self.assertEqual(run(c, 20.25, 40, power=100, hr=115), 1)
        self.assertTrue(c.gate_open)

    def test_open_gate_stays_open_when_power_drops(self):
        c = Controller(cfg(source_mode="smart", down_delay_s=0), 3)
        c.expect_power = c.expect_hr = True
        run(c, 0, 20, power=200, hr=140)
        run(c, 20.25, 40, power=0, hr=140)
        self.assertTrue(c.gate_open)
        self.assertNotIn("rozjetí", c.reason)

    def test_missing_sensor_is_not_required(self):
        c = Controller(cfg(source_mode="power"), 3)
        c.expect_power, c.expect_hr = True, False
        self.assertEqual(run(c, 0, 20, power=100), 1)

    def test_disabled(self):
        c = Controller(cfg(source_mode="hr", start_gate=False), 3)
        c.expect_power = c.expect_hr = True
        self.assertEqual(run(c, 0, 20, hr=120), 1)

    def test_smooth_output_waits_too(self):
        c = Controller(cfg(source_mode="max", output_mode="smooth"), 3)
        c.expect_power = c.expect_hr = True
        run(c, 0, 20, hr=130)
        self.assertEqual(c.pct, 0)


if __name__ == "__main__":
    unittest.main()
