"""Síla signálu (RSSI), % příjmu podle slotů donglu a zobrazení DFA-alpha1 (lišta, web)."""
import unittest
from types import SimpleNamespace as NS

from antfan import overlay, usb_diag, web
from antfan.config import AppConfig
from antfan.rx import HR_TYPE, PM_TYPE, RxMonitor, ext_rssi

PAGE = [0x10, 1, 0xFF, 90, 0, 0, 200, 0]


def ext(rssi, flag=0xC0):
    tail = [flag]
    if flag & 0x80:
        tail += [0x39, 0x30, 11, 5]
    if flag & 0x40:
        tail += [0x20, rssi & 0xFF, 0xA0]
    return PAGE + tail


class RssiTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(ext_rssi(ext(-52)), -52)
        self.assertEqual(ext_rssi(ext(-70, flag=0x40)), -70)  # bez ID kanálu
        self.assertIsNone(ext_rssi(PAGE))
        self.assertIsNone(ext_rssi(PAGE + [0x80, 1, 2, 3, 4]))  # jen ID, RSSI dongle neposlal

    def test_median_follows_distance(self):
        m = RxMonitor(1, PM_TYPE, 0.0)
        t = 0.0
        while t < 10:
            m.on_page(ext(-75 if t < 5 else -45), t)
            t += 0.25
        self.assertEqual(m.rssi(10.0), -45)  # senzor u antény => silnější signál
        self.assertIsNone(RxMonitor(2, PM_TYPE, 0.0).rssi(10.0))


class SlotQualityTest(unittest.TestCase):
    def test_late_delivery_does_not_lower_quality(self):
        """Dongle hlásí každý slot: zprávy vyzvednuté pozdě (vytížené PC) nejsou ztráta."""
        m = RxMonitor(1, HR_TYPE, 0.0)
        m.on_event(usb_diag.EV_RX_FAIL, 0.0)
        t = 0.1
        while t < 10:
            # zprávy přicházejí v dávkách po 1 s
            for _ in range(4):
                m.on_page(PAGE, round(t))
            t += 1.0
        self.assertEqual(m.quality(9.5), 100)

    def test_reported_fails_count(self):
        m = RxMonitor(1, HR_TYPE, 0.0)
        t, i = 0.0, 0
        while t < 10:
            if i % 4 == 0:
                m.on_event(usb_diag.EV_RX_FAIL, t)
            else:
                m.on_page(PAGE, t)
            t += 1 / m.rate_hz
            i += 1
        self.assertAlmostEqual(m.quality(10.0), 75, delta=2)


def make_app(selected=((5, 120),), alpha=None, state="monitoring"):
    cfg = AppConfig()
    ctrl = NS(level=1, reason="výkon", hr_now=140, power_gap_s=0.0)
    return NS(cfg=cfg, controller=ctrl, backend=NS(state=state), auto_var=NS(get=lambda: True),
              sim_var=NS(get=lambda: True), manual_level=0, fan_ok=True, drink=NS(current=None),
              devices={}, selected=set(selected), dfa_alpha=alpha)


class DfaViewTest(unittest.TestCase):
    def test_na_while_computing(self):
        st = overlay.overlay_state(make_app())
        self.assertEqual((st["dfa"], st["dfa_zone"]), ("α1 N/A", None))

    def test_value_and_zone(self):
        st = overlay.overlay_state(make_app(alpha=0.62))
        self.assertEqual((st["dfa"], st["dfa_zone"]), ("α1 0,62", "high"))

    def test_hidden_without_strap_or_measuring(self):
        self.assertEqual(overlay.overlay_state(make_app(selected=((7, 11),)))["dfa"], "")
        self.assertEqual(overlay.overlay_state(make_app(state="idle", alpha=0.9))["dfa"], "")
        app = make_app(alpha=0.9)
        app.cfg.overlay_dfa = False
        self.assertEqual(overlay.overlay_state(app)["dfa"], "")

    def test_text_color_on_tint(self):
        self.assertEqual(overlay.zone_text_color("high"), "#1c1d20")
        self.assertEqual(overlay.zone_text_color("aerobic"), "#ffffff")

    def test_web_page_has_tile(self):
        for lang in ("cs", "en"):
            page = web.render_page(lang)
            self.assertIn('id="dt"', page)
            self.assertIn("dfa_show", page)
            self.assertIn("r.dbm", page)


if __name__ == "__main__":
    unittest.main()
