"""DFA-alpha1: RR z ANT+ a Bluetooth, výpočet, zóny, záznam jízdy."""
import datetime as dt
import random
import statistics
import tempfile
import unittest
from pathlib import Path

from antfan import hrv, ride


def white(rnd, n):
    return [800 + rnd.gauss(0, 30) for _ in range(n)]


def brown(rnd, n):
    x, out = 0.0, []
    for _ in range(n):
        x += rnd.gauss(0, 5)
        out.append(800 + x)
    return out


class Dfa(unittest.TestCase):
    def test_white_noise_is_half(self):
        rnd = random.Random(1)
        a = statistics.mean(hrv.dfa_alpha1(white(rnd, 250)) for _ in range(20))
        self.assertAlmostEqual(a, 0.5, delta=0.1)

    def test_random_walk_is_one_and_half(self):
        rnd = random.Random(2)
        a = statistics.mean(hrv.dfa_alpha1(brown(rnd, 250)) for _ in range(20))
        self.assertAlmostEqual(a, 1.5, delta=0.15)

    def test_too_short(self):
        self.assertIsNone(hrv.dfa_alpha1([800.0] * 20))

    def test_zones(self):
        self.assertEqual(hrv.zone(0.75), hrv.ZONE_AEROBIC)
        self.assertEqual(hrv.zone(0.749), hrv.ZONE_AEROBIC)   # zobrazí se 0,75
        self.assertEqual(hrv.zone(0.74), hrv.ZONE_HIGH)
        self.assertEqual(hrv.zone(0.5), hrv.ZONE_HIGH)
        self.assertEqual(hrv.zone(0.49), hrv.ZONE_ANAEROBIC)
        self.assertIsNone(hrv.zone(None))


class Sources(unittest.TestCase):
    def test_ant_page4_gives_rr(self):
        r = hrv.AntRR()
        self.assertEqual(r.feed([0x04, 0, 0, 0, 0x00, 0x04, 10, 70]), [])  # první stránka
        # úder v 2048/1024 s, předchozí v 1024/1024 s => 1000 ms
        self.assertEqual(r.feed([0x84, 0, 0x00, 0x04, 0x00, 0x08, 11, 70]), [1000.0])
        self.assertEqual(r.feed([0x84, 0, 0x00, 0x04, 0x00, 0x08, 11, 70]), [])  # stejný úder

    def test_ant_other_page_needs_consecutive_beats(self):
        r = hrv.AntRR()
        r.feed([0x00, 0xFF, 0xFF, 0xFF, 0x00, 0x04, 10, 70])
        self.assertEqual(r.feed([0x00, 0xFF, 0xFF, 0xFF, 0x00, 0x07, 11, 70]), [750.0])
        self.assertEqual(r.feed([0x00, 0xFF, 0xFF, 0xFF, 0x00, 0x0D, 13, 70]), [])  # vypadl úder

    def test_ant_time_wraps(self):
        r = hrv.AntRR()
        r.feed([0x00, 0, 0, 0, 0x00, 0xFE, 1, 70])           # 65024
        self.assertEqual(r.feed([0x00, 0, 0, 0, 0x00, 0x02, 2, 70]), [1000.0])  # 512 po přetečení

    def test_ble_rr(self):
        # flags: 8bit tep, RR přítomné; tep 72; RR 1024 a 768 (1/1024 s)
        data = bytes([0x10, 72, 0x00, 0x04, 0x00, 0x03])
        self.assertEqual(hrv.parse_ble_rr(data), [1000.0, 750.0])
        self.assertEqual(hrv.parse_ble_rr(bytes([0x00, 72])), [])
        # 16bit tep + energie
        data = bytes([0x19, 72, 0, 0x10, 0x00, 0x00, 0x04])
        self.assertEqual(hrv.parse_ble_rr(data), [1000.0])


class Tracker(unittest.TestCase):
    def feed(self, tr, rr, t0=0.0):
        t = t0
        for v in rr:
            t += v / 1000
            tr.add([v], t)
        return t

    def test_needs_enough_data(self):
        tr = hrv.DfaTracker()
        t = self.feed(tr, [800.0 + (i % 3) for i in range(40)])
        self.assertIsNone(tr.update(t))

    def test_value_after_two_minutes(self):
        tr = hrv.DfaTracker()
        t = self.feed(tr, white(random.Random(3), 160))
        a = tr.update(t)
        self.assertIsNotNone(a)
        self.assertAlmostEqual(a, 0.5, delta=0.25)

    def test_too_many_artifacts_hide_value(self):
        rnd = random.Random(4)
        rr = white(rnd, 160)
        for i in range(0, 160, 12):   # ~8 % vynechaných úderů (dvojnásobný RR)
            rr[i] = 1600.0
        tr = hrv.DfaTracker()
        t = self.feed(tr, rr)
        self.assertIsNone(tr.update(t))
        self.assertGreater(tr.artifact_pct, 5)

    def test_sim_follows_target(self):
        rnd = random.Random(5)
        for target in (1.1, 0.6, 0.3):
            vals = []
            for _ in range(10):
                s = hrv.SimRR(rnd)
                vals.append(hrv.dfa_alpha1([s.next(140, target) for _ in range(250)]))
            self.assertEqual(hrv.zone(statistics.mean(vals)), hrv.zone(target), target)


class Ride(unittest.TestCase):
    def test_stats_and_csv(self):
        rec = ride.RideRecorder(dt.datetime(2026, 12, 6, 10, 0))
        for i in range(600):
            a = 0.9 if i < 300 else (0.6 if i < 450 else 0.4)
            rec.add(float(i), 200, 200, 85, 140, 1, 250, 185, None if i < 10 else a)
        st = ride.compute(rec.samples, rec.start)
        self.assertEqual([round(x) for x in st.dfa_zones], [290, 150, 150])
        self.assertAlmostEqual(st.avg_dfa, (290 * 0.9 + 150 * 0.6 + 150 * 0.4) / 590, places=3)
        with tempfile.TemporaryDirectory() as d:
            path = ride.save_csv(rec.samples, rec.start, Path(d))
            samples, _start = ride.load_csv(path)
        self.assertIsNone(samples[0].dfa)
        self.assertEqual(samples[-1].dfa, 0.4)

    def test_old_csv_without_dfa(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "2026-01-01_1000.csv"
            p.write_text("cas_s;cas;vykon_w;vykon_prumer_w;kadence_rpm;tep_bpm;ventilator;ftp;max_tep\n"
                         "0;10:00:00;200;200;85;140;1;250;185\n", encoding="utf-8-sig")
            samples, _start = ride.load_csv(p)
        self.assertIsNone(samples[0].dfa)
        self.assertEqual(ride.compute(samples, _start).dfa_zones, [])


if __name__ == "__main__":
    unittest.main()
