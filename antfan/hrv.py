"""Variabilita tepu z hrudního pásu: RR intervaly a DFA-alpha1.

DFA-alpha1 (detrended fluctuation analysis, krátkodobý exponent) popisuje,
jak „uspořádaně“ se mění intervaly mezi údery srdce. V klidu a při lehké
zátěži je kolem 1 i výš, s rostoucí intenzitou klesá:

* ≥ 0,75  aerobní zóna (pod aerobním prahem, VT1 ≈ 0,75),
* 0,50–0,75  vysoce aerobní zóna (mezi prahy),
* < 0,50  anaerobní zóna (nad anaerobním prahem, VT2 ≈ 0,5).

Počítá se podle Rogerse a Gronwalda: posledních 120 s RR intervalů, okna
4–16 úderů, artefakty (vynechaný nebo navíc zachycený úder) se vyřadí.
Když je artefaktů víc než 5 %, hodnota se nezobrazí, protože by byla
nespolehlivá. Potřebuje hrudní pás, který posílá přesné časy úderů
(ANT+ i Bluetooth to umí, optické snímače na zápěstí ne).
"""
from __future__ import annotations

import math
import threading
from collections import deque

from .i18n import N_

WINDOW_S = 120.0          # délka okna pro výpočet
MIN_BEATS = 80            # méně úderů => ještě nevíme
MIN_SPAN_S = 90.0         # okno musí být pokryté aspoň takhle dlouho
UPDATE_S = 5.0            # jak často přepočítat
MAX_ARTIFACT_PCT = 5.0    # víc artefaktů => hodnota by byla nespolehlivá
RR_MIN_MS, RR_MAX_MS = 250.0, 2000.0
BOX_SIZES = range(4, 17)

# zóny: (spodní mez, klíč, popis)
ZONE_AEROBIC, ZONE_HIGH, ZONE_ANAEROBIC = "aerobic", "high", "anaerobic"
ZONE_NAMES = {
    ZONE_AEROBIC: N_("aerobní"),
    ZONE_HIGH: N_("vysoce aerobní"),
    ZONE_ANAEROBIC: N_("anaerobní"),
}
# barvy zón (stejné ve světlém i tmavém motivu, jsou na barevném podkladu čitelné)
ZONE_COLORS = {ZONE_AEROBIC: "#2E9E4F", ZONE_HIGH: "#E0B000", ZONE_ANAEROBIC: "#D93A3A"}


def zone(alpha: float | None) -> str | None:
    if alpha is None:
        return None
    a = round(alpha, 2)  # 0,749 se zobrazí jako 0,75 => zelená
    if a >= 0.75:
        return ZONE_AEROBIC
    if a >= 0.5:
        return ZONE_HIGH
    return ZONE_ANAEROBIC


# ============================================================ RR z hrudního pásu
class AntRR:
    """RR intervaly (ms) ze stránek ANT+ HRM.

    Každá stránka nese čas posledního úderu (1/1024 s) a počítadlo úderů.
    Stránka 4 navíc čas předchozího úderu, takže RR jde spočítat i z jediné
    stránky. Když mezi stránkami přibylo víc úderů (vypadla zpráva), RR mezi
    nimi neznáme – vrátí se jen ty, které jsou jisté.
    """

    def __init__(self):
        self._count: int | None = None
        self._time: int | None = None

    def feed(self, data) -> list[float]:
        if len(data) < 8:
            return []
        page = data[0] & 0x7F
        evt = data[4] | (data[5] << 8)
        count = data[6]
        out: list[float] = []
        if self._count is not None and count != self._count:
            beats = (count - self._count) & 0xFF
            if page == 4:
                prev = data[2] | (data[3] << 8)
                out.append(((evt - prev) & 0xFFFF) * 1000.0 / 1024.0)
            elif beats == 1 and self._time is not None:
                out.append(((evt - self._time) & 0xFFFF) * 1000.0 / 1024.0)
        self._count, self._time = count, evt
        return [rr for rr in out if RR_MIN_MS <= rr <= RR_MAX_MS]


def parse_ble_rr(data: bytes) -> list[float]:
    """RR intervaly (ms) z Bluetooth Heart Rate Measurement (0x2A37)."""
    if len(data) < 2:
        return []
    flags = data[0]
    off = 3 if flags & 0x01 else 2
    if flags & 0x08:      # Energy Expended
        off += 2
    if not flags & 0x10:  # RR intervaly nejsou
        return []
    out = []
    while off + 1 < len(data):
        rr = (data[off] | (data[off + 1] << 8)) * 1000.0 / 1024.0
        off += 2
        if RR_MIN_MS <= rr <= RR_MAX_MS:
            out.append(rr)
    return out


# ============================================================ DFA
def clean_rr(rr: list[float]) -> tuple[list[float], int]:
    """Vyřadí artefakty: úder o víc než 20 % mimo medián okolí. Vrátí (čisté, počet vyřazených)."""
    out, bad = [], 0
    n = len(rr)
    for i, v in enumerate(rr):
        nb = sorted(rr[max(0, i - 5):i] + rr[i + 1:i + 6])
        if nb:
            med = nb[len(nb) // 2]
            if abs(v - med) > 0.2 * med:
                bad += 1
                continue
        out.append(v)
    return out, bad


def _fluct(y: list[float], n: int) -> float | None:
    """Střední kvadratická odchylka od lineárního trendu v oknech délky n (dopředu i odzadu)."""
    total, cnt = 0.0, 0
    N = len(y)
    segs = N // n
    if segs < 2:
        return None
    tm = (n - 1) / 2.0
    stt = sum((t - tm) ** 2 for t in range(n))
    starts = [k * n for k in range(segs)] + [N - (k + 1) * n for k in range(segs)]
    for s0 in starts:
        seg = y[s0:s0 + n]
        ym = sum(seg) / n
        slope = sum((t - tm) * (v - ym) for t, v in enumerate(seg)) / stt
        for t, v in enumerate(seg):
            r = v - (ym + slope * (t - tm))
            total += r * r
        cnt += n
    return math.sqrt(total / cnt)


def dfa_alpha1(rr: list[float]) -> float | None:
    """Krátkodobý exponent DFA (okna 4–16 úderů) z řady RR intervalů."""
    if len(rr) < 2 * max(BOX_SIZES):
        return None
    m = sum(rr) / len(rr)
    y, acc = [], 0.0
    for v in rr:
        acc += v - m
        y.append(acc)
    xs, ys = [], []
    for n in BOX_SIZES:
        f = _fluct(y, n)
        if f is None or f <= 0:
            continue
        xs.append(math.log10(n))
        ys.append(math.log10(f))
    if len(xs) < 3:
        return None
    xm, ym = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - xm) ** 2 for x in xs)
    return sum((x - xm) * (y_ - ym) for x, y_ in zip(xs, ys)) / sxx


class DfaTracker:
    """Průběžné DFA-alpha1 z RR intervalů. add() smí volat jiné vlákno."""

    def __init__(self):
        self._lock = threading.Lock()
        self._rr: deque[tuple[float, float]] = deque()   # (čas, RR ms)
        self._last_calc = -1e9
        self.alpha: float | None = None
        self.artifact_pct: float | None = None
        self.beats = 0

    def reset(self) -> None:
        with self._lock:
            self._rr.clear()
            self._last_calc = -1e9
            self.alpha = self.artifact_pct = None
            self.beats = 0

    def add(self, rr_ms: list[float], now: float) -> None:
        with self._lock:
            for rr in rr_ms:
                self._rr.append((now, rr))
            while self._rr and now - self._rr[0][0] > WINDOW_S:
                self._rr.popleft()

    def update(self, now: float) -> float | None:
        """Přepočítá nejvýš jednou za UPDATE_S; vrátí aktuální hodnotu (None = nevíme)."""
        with self._lock:
            while self._rr and now - self._rr[0][0] > WINDOW_S:
                self._rr.popleft()
            if now - self._last_calc < UPDATE_S:
                return self.alpha
            self._last_calc = now
            rr = [v for _, v in self._rr]
            span = now - self._rr[0][0] if self._rr else 0.0
        self.beats = len(rr)
        if len(rr) < MIN_BEATS or span < MIN_SPAN_S:
            self.alpha = None
            self.artifact_pct = None
            return None
        clean, bad = clean_rr(rr)
        self.artifact_pct = 100.0 * bad / len(rr)
        if self.artifact_pct > MAX_ARTIFACT_PCT:
            self.alpha = None
            return None
        a = dfa_alpha1(clean)
        self.alpha = None if a is None else max(0.0, min(2.0, a))
        return self.alpha


# ============================================================ simulace
class SimRR:
    """RR intervaly pro režim Simulace s nastavitelným DFA-alpha1.

    AR(1) šum kolem průměrného RR: koeficient phi určuje krátkodobou
    korelaci a tím alpha1 (phi −0,4 ≈ 0,38, 0 ≈ 0,58, 0,6 ≈ 1,05).
    """

    def __init__(self, rnd=None):
        import random

        self._rnd = rnd or random.Random()
        self._x = 0.0
        self.next_beat: float | None = None

    @staticmethod
    def target_alpha(t: float) -> float:
        """Pomalá vlna přes všechny tři zóny (perioda ~6 min), ať je v simulaci vidět každá barva."""
        return 0.75 + 0.45 * math.sin(t / 60.0)

    def next(self, hr: float, alpha: float) -> float:
        phi = max(-0.7, min(0.85, (alpha - 0.58) / 0.75))
        self._x = phi * self._x + self._rnd.gauss(0.0, 14.0)
        return max(RR_MIN_MS, min(RR_MAX_MS, 60000.0 / max(40.0, hr) + self._x))

    def beats(self, now: float, t: float, hr: float) -> list[float]:
        """RR intervaly úderů, které „proběhly“ do času now."""
        if self.next_beat is None:
            self.next_beat = now
        out = []
        while now >= self.next_beat and len(out) < 10:
            rr = self.next(hr, self.target_alpha(t))
            out.append(rr)
            self.next_beat += rr / 1000.0
        if now - self.next_beat > 5:  # uspaný počítač apod.
            self.next_beat = now
        return out
