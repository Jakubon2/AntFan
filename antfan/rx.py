"""Příjem z jednoho senzoru: kvalita signálu, dekódování výkonu, diagnostika.

Proč vlastní dekódování výkonu (a ne openant PowerMeter.on_device_data):
openant hlásí výkon jen tehdy, když se v datech změní čítač událostí.
Když pár zpráv vypadne (rádio, rušení USB 3.0), nebo trenažér čítač
neposune, program pak nedostane nic a po 3 s ukáže 0 W – i když jezdec
šlape. Tady se výkon bere z KAŽDÉ přijaté stránky a nulu hlásíme jen
tehdy, když zprávy chodí, ale čítač stojí (= opravdu se nešlape).
Když zprávy nechodí vůbec, je to výpadek příjmu a řeší ho Controller
(drží poslední hodnotu).
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from .i18n import _, N_

log = logging.getLogger("antfan.rx")

HR_TYPE = 120
PM_TYPE = 11
FE_TYPE = 17

# kanálové periody (1/32768 s) dle profilů ANT+ → očekávaný počet zpráv za s
PERIODS = {HR_TYPE: 8070, PM_TYPE: 8182, FE_TYPE: 8192}
NAMES = {HR_TYPE: N_("Tep"), PM_TYPE: N_("Powermetr"), FE_TYPE: N_("Trenažér")}

COAST_S = 3.5        # čítač událostí stojí déle => nešlape se => 0 W
GAP_WARN_S = 1.5     # mezera mezi zprávami, která se zapíše do logu
SUMMARY_S = 5.0      # jak často psát souhrn příjmu do logu
RATE_WINDOW_S = 5.0  # okno pro výpočet % příjmu

# příčina výpadku podle hlášení donglu (do logu)
CAUSE_LOG = {
    "radio": "dongle zprávy čekal, ale od senzoru nepřišly (rádio: senzor, dosah, rušení, Bluetooth)",
    "radio-lost": "dongle ztratil spojení se senzorem a hledal ho znovu (senzor nevysílal nebo nebyl slyšet)",
    "pc": "dongle zmeškané zprávy nehlásil, ztratily se cestou do PC (USB, ovladač, vytížený počítač)",
    "unknown": "příčinu dongle neuvedl",
}


def ext_rssi(data) -> int | None:
    """Síla signálu v dBm z rozšířené zprávy (LIB_CONFIG 0x40), jinak None.

    Za 8 bajty stránky je bajt příznaků, pak ID kanálu (4 B, příznak 0x80)
    a RSSI (3 B, příznak 0x40: typ měření 0x20, hodnota se znaménkem, práh).
    """
    if len(data) < 12:
        return None
    flag = data[8]
    if not flag & 0x40:
        return None
    off = 9 + (4 if flag & 0x80 else 0)
    if len(data) < off + 2 or data[off] != 0x20:
        return None
    v = data[off + 1]
    v = v - 256 if v > 127 else v
    return v if -127 < v < 20 else None


def decode_power(device_type: int, data) -> tuple[int, int, int | None] | None:
    """Vrátí (čítač událostí, okamžitý výkon W, kadence) nebo None, když stránka není výkonová."""
    page = data[0]
    if device_type == PM_TYPE and page == 0x10:
        ev, inst, cad = data[1], data[6] | (data[7] << 8), data[3]
        if inst == 0xFFFF:
            return None
    elif device_type == FE_TYPE and page == 0x19:
        ev, inst, cad = data[1], data[5] | ((data[6] & 0x0F) << 8), data[2]
        if inst == 0xFFF:
            return None
    else:
        return None
    if inst > 3000:  # nesmysl / poškozená zpráva
        return None
    return ev, inst, (None if cad == 0xFF else cad)


def decode_speed(device_type: int, data) -> float | None:
    """Rychlost v km/h z FE-C stránky 0x10 (General FE Data, byty 4–5 = 0,001 m/s), jinak None.

    Rouvy a podobné aplikace sem promítají rychlost z virtuální trasy.
    Rychlost z BLE FTMS (Indoor Bike Data) se posílá stejně jako ("value", key, "speed", km/h).
    """
    if device_type != FE_TYPE or data[0] != 0x10:
        return None
    raw = data[4] | (data[5] << 8)
    if raw == 0xFFFF:
        return None
    kmh = raw * 0.0036
    return kmh if kmh <= 150 else None


class RxMonitor:
    """Sleduje jeden otevřený kanál. on_page() se volá z vlákna openant."""

    def __init__(self, device_id: int, device_type: int, now: float):
        self.device_id = device_id
        self.device_type = device_type
        self.label = f"{NAMES.get(device_type, device_type)} #{device_id}"
        self.rate_hz = 32768 / PERIODS.get(device_type, 8192)
        self._lock = threading.Lock()
        self._times: deque[float] = deque()
        self._started = now
        self._last_page: float | None = None
        # výkon
        self._last_ev: int | None = None
        self._last_ev_change = now
        self._last_power: tuple[int, int | None] | None = None
        # diagnostika za aktuální souhrnné okno
        self._win_start = now
        self._win_pages = 0
        self._win_kinds: Counter = Counter()
        self._win_ev_changes = 0
        self._win_coast = 0
        self._win_max_gap = 0.0
        self.total_pages = 0
        self.total_gaps = 0
        self.silence_logged = False
        self.key = (device_id, device_type)
        self._pending_gap: tuple[float, float] | None = None
        # události kanálu z donglu (viz usb_diag._patch_channel_events)
        self._fails_since_page = 0
        self._search_since_page = False
        self._win_fail = 0
        self._win_search = 0
        self.total_fail = 0
        self.last_gap_cause: str | None = None
        # časové sloty kanálu: (čas, True = zpráva přišla / False = dongle hlásí, že nepřišla)
        self._slots: deque[tuple[float, bool]] = deque()
        self._rssi: deque[tuple[float, int]] = deque()
        self._win_rssi: list[int] = []

    # --------------------------------------------------------------- události donglu
    def on_event(self, code: int, now: float | None = None) -> None:
        """Událost kanálu: 2 = zpráva od senzoru nepřišla, 8 = ztráta synchronizace."""
        with self._lock:
            if code == 2:
                self._fails_since_page += 1
                self._win_fail += 1
                self.total_fail += 1
                self._add_slot(time.monotonic() if now is None else now, False)
            elif code == 8:
                self._search_since_page = True
                self._win_search += 1

    def _add_slot(self, now: float, ok: bool) -> None:
        self._slots.append((now, ok))
        while self._slots and now - self._slots[0][0] > 2 * RATE_WINDOW_S:
            self._slots.popleft()

    def _gap_cause(self, gap: float) -> str:
        """Kde se zprávy během mezery ztratily (podle hlášení donglu)."""
        expected = max(1.0, gap * self.rate_hz - 1)
        if self._search_since_page:
            return "radio-lost"
        if self._fails_since_page >= 0.5 * expected:
            return "radio"
        if self.total_fail == 0:
            # dongle zmeškané zprávy zatím nikdy nehlásil (některé klony to
            # nedělají) – z jeho mlčení nic nevyvodíme
            return "unknown"
        return "pc"

    # --------------------------------------------------------------- příjem
    def on_page(self, data, now: float) -> tuple[int, int | None] | None:
        """Zpracuje stránku; u výkonových senzorů vrátí (W, kadence) nebo None."""
        with self._lock:
            gap = None if self._last_page is None else now - self._last_page
            self._last_page = now
            if self.silence_logged:
                self.silence_logged = False
                log.info("Kanál %s znovu přijímá", self.label)
            self._times.append(now)
            while self._times and now - self._times[0] > 2 * RATE_WINDOW_S:
                self._times.popleft()
            self.total_pages += 1
            self._win_pages += 1
            self._add_slot(now, True)
            rssi = ext_rssi(data)
            if rssi is not None:
                self._rssi.append((now, rssi))
                self._win_rssi.append(rssi)
                while self._rssi and now - self._rssi[0][0] > RATE_WINDOW_S:
                    self._rssi.popleft()
            self._win_kinds[data[0]] += 1
            if gap is not None:
                self._win_max_gap = max(self._win_max_gap, gap)
                if gap >= GAP_WARN_S:
                    self.total_gaps += 1
                    self._pending_gap = (now - gap, now)
                    cause = self.last_gap_cause = self._gap_cause(gap)
                    log.warning("Výpadek příjmu %s: %.1f s bez jediné zprávy – %s (dongle hlásil %d zmeškaných zpráv)",
                                self.label, gap, CAUSE_LOG[cause], self._fails_since_page)
            self._fails_since_page = 0
            self._search_since_page = False

            result = None
            dec = decode_power(self.device_type, data)
            if dec is not None:
                ev, inst, cad = dec
                if ev != self._last_ev:
                    if self._last_ev is not None:
                        self._win_ev_changes += 1
                    self._last_ev = ev
                    self._last_ev_change = now
                if now - self._last_ev_change > COAST_S:
                    self._win_coast += 1
                    result = (0, 0)
                else:
                    result = (inst, cad)
                self._last_power = result

            if now - self._win_start >= SUMMARY_S:
                self._log_summary(now)
            return result

    def _log_summary(self, now: float) -> None:
        span = now - self._win_start
        pct = 100.0 * self._win_pages / max(1e-6, span * self.rate_hz)
        kinds = " ".join(f"{k:#04x}:{n}" for k, n in sorted(self._win_kinds.items()))
        extra = ""
        if self.device_type in (PM_TYPE, FE_TYPE):
            p = self._last_power
            extra = (f", změn čítače {self._win_ev_changes}, stání čítače {self._win_coast}×"
                     f", P={p[0] if p else '-'} W, kad={p[1] if p else '-'}")
        if self._win_rssi:
            r = sorted(self._win_rssi)
            extra += f", RSSI {r[len(r) // 2]} dBm ({r[0]}…{r[-1]})"
        log.info("Příjem %s: %d zpráv/%.1f s (%.0f %%), dongle hlásí zmeškaných %d, ztráta spojení %d×"
                 ", max mezera %.2f s%s, stránky %s",
                 self.label, self._win_pages, span, min(pct, 999), self._win_fail, self._win_search,
                 self._win_max_gap, extra, kinds)
        self._win_rssi = []
        self._win_fail = 0
        self._win_search = 0
        self._win_start = now
        self._win_pages = 0
        self._win_kinds.clear()
        self._win_ev_changes = 0
        self._win_coast = 0
        self._win_max_gap = 0.0

    def take_gap(self) -> tuple[float, float] | None:
        """Výpadek, který právě skončil (začátek, konec), jednou."""
        with self._lock:
            g, self._pending_gap = self._pending_gap, None
            return g

    def received_between(self, a: float, b: float) -> bool:
        with self._lock:
            return any(a < t < b for t in self._times)

    def silent_for(self, now: float) -> float:
        with self._lock:
            return now - (self._last_page if self._last_page is not None else self._started)

    # --------------------------------------------------------------- pro GUI
    def quality(self, now: float) -> int | None:
        """Kolik % zpráv od senzoru přišlo za posledních 5 s (None = ještě nevíme).

        Dongle u každého časového slotu kanálu pošle buď zprávu, nebo hlášení,
        že nepřišla (EVENT_RX_FAIL). Když to hlásí, počítá se přijato / slotů –
        to nezávisí na tom, kdy si program zprávy z USB vyzvedl (dřív při
        vytíženém PC údaj skákal 75–100 %, i když rádio nic neztratilo).
        Dongle, který zmeškané zprávy nehlásí, a ztráty cestou do PC: počet
        zpráv proti očekávanému počtu podle periody kanálu.
        """
        with self._lock:
            window = min(RATE_WINDOW_S, now - self._started)
            if window < 2.0:
                return None
            ok = fail = 0
            for t, good in self._slots:
                if now - t <= window:
                    if good:
                        ok += 1
                    else:
                        fail += 1
        expected = window * self.rate_hz
        by_time = 100.0 * ok / expected
        if self.total_fail and ok + fail >= 0.8 * expected:
            return int(round(100.0 * ok / (ok + fail)))
        return int(min(100, round(by_time)))

    def rssi(self, now: float) -> int | None:
        """Medián síly signálu v dBm za posledních 5 s (None = dongle RSSI nehlásí)."""
        with self._lock:
            vals = sorted(v for t, v in self._rssi if now - t <= RATE_WINDOW_S)
        return vals[len(vals) // 2] if vals else None


class GapClassifier:
    """Rozliší, jestli vypadávají všechny senzory zároveň, nebo jen jeden.

    * všechny zároveň  => problém je na straně PC: dongle, USB port, rušení
      u donglu, vytížený počítač,
    * jen jeden senzor => problém je u senzoru: jeho Bluetooth spojení
      s Rouvy (rádio se dělí mezi BT a ANT+), baterie, dosah.
    """

    WINDOW_S = 300.0

    def __init__(self):
        self._lock = threading.Lock()
        self._events: deque[tuple[float, str, str]] = deque()  # (čas, druh, senzor)
        self._last_all_end = 0.0

    def after_page(self, mon: RxMonitor, monitors) -> None:
        gap = mon.take_gap()
        if gap is None:
            return
        others = [m for m in monitors if m is not mon]
        if not others:
            return
        start, end = gap
        with self._lock:
            if mon.last_gap_cause == "pc":
                # dongle zmeškané zprávy nehlásil => senzor vysílal, ztratilo se to v PC
                if start >= self._last_all_end:
                    self._last_all_end = end
                    self._events.append((end, "all", ""))
                log.warning("Výpadek %s (%.1f s): zprávy se ztratily mezi donglem a programem – "
                            "příčina je na straně PC: USB port, ovladač, vytížený počítač", mon.label, end - start)
            elif any(m.received_between(start + 0.3, end - 0.3) for m in others):
                self._events.append((end, "single", mon.label))
                log.warning("Výpadek jen u %s (%.1f s), ostatní senzory přijímaly – "
                            "příčina je u senzoru (Bluetooth, baterie, dosah)", mon.label, end - start)
            elif start >= self._last_all_end:
                self._last_all_end = end
                self._events.append((end, "all", ""))
                log.warning("Výpadek VŠECH senzorů zároveň (%.1f s) – příčina je na straně PC: "
                            "dongle, USB port, rušení u donglu nebo vytížený počítač", end - start)

    def summary(self, now: float) -> tuple[int, dict[str, int]]:
        """(počet společných výpadků, {senzor: počet vlastních výpadků}) za 5 min."""
        with self._lock:
            while self._events and now - self._events[0][0] > self.WINDOW_S:
                self._events.popleft()
            all_n = sum(1 for _, k, _ in self._events if k == "all")
            single: dict[str, int] = {}
            for _u, k, lbl in self._events:
                if k == "single":
                    single[lbl] = single.get(lbl, 0) + 1
            return all_n, single
