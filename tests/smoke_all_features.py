import sys, json, os, tempfile, urllib.request
os.environ["ANTFAN_HOME"] = tempfile.mkdtemp(prefix="antfan-smoke-")
sys.path.insert(0, ".")
import tkinter as tk
from antfan import app as A, config, overlay
cfg = config.AppConfig(simulation=True)
cfg.overlay_enabled = True; cfg.web_autostart = True; cfg.web_port = 18686; cfg.web_key = "testkey"
cfg.drink_enabled = True; cfg.drink_interval_min = 0.3
c = cfg.control; c.source_mode = "wind"; c.lead_enabled = True
config.save(cfg)
root = tk.Tk(); a = A.App(root)
errs = []
def h(*e): errs.append(e); __import__("traceback").print_exception(*e)
root.report_callback_exception = h
def at(t, fn): root.after(int(t*1000), fn)
at(0.6, a.on_scan)
def select():
    class E: pass
    for iid in ("23456:120", "61234:17"):
        e = E(); e.y = a.tree.bbox(iid)[1] + 2; a.on_tree_click(e)
    a.settings.withdraw(); a.on_run_toggle()
at(7, select)
seen = {"reasons": set(), "alerts": set()}
def rep(tag):
    st = overlay.overlay_state(a)
    seen["reasons"].add(a.controller.reason.split(" ")[0]); [seen["alerts"].add(x.split(" ·")[0]) for x in st["alerts"]]
    try:
        js = json.loads(urllib.request.urlopen("http://127.0.0.1:18686/m/testkey/api/state", timeout=3).read())
        web = (js.get("level"), js.get("pct"), js.get("reason"), bool(js.get("drink")), js.get("hint","")[:40])
    except Exception as e: web = f"ERR {e}"
    print(tag, "| ctrl", a.controller.level, a.controller.pct, a.controller.reason, "| speed", a.controller.speed_now,
          "| overlay", st["level_text"], st["reason"], st["second"], st["alerts"], "| web", web, "| batt", a.battery, flush=True)
def preload_dfa():  # 150 s RR do minulosti, ať je DFA vidět hned (jinak až po 90 s jízdy)
    import random, time as _t
    from antfan.hrv import SimRR
    a.dfa.reset()
    sr, now = SimRR(random.Random(7)), _t.monotonic()
    t = now - 150
    while t < now:
        rr = sr.next(140, 0.6); t += rr / 1000; a.dfa.add([rr], t)
    a.dfa._last_calc = -1e9
at(25, preload_dfa)
def dfa_check():
    st = overlay.overlay_state(a)
    lbl = getattr(a.overlay, "lbl_dfa", None)
    print("dbg", a.backend.state, a.dfa.beats, a.dfa.artifact_pct, len(a.dfa._rr), a.controller.reason, flush=True)
    print("dfa", a.dfa_alpha, st["dfa"], st["dfa_zone"], "label", lbl.cget("text") if lbl else None,
          lbl.cget("fg") if lbl else None, "rec", a.ride_rec.samples[-1].dfa if a.ride_rec else None, flush=True)
    seen["dfa"] = st["dfa_zone"]
at(35, dfa_check)
def summary_dfa():
    import datetime as dt
    from antfan import ride
    rec = ride.RideRecorder(dt.datetime.now())
    for i in range(400):
        rec.add(float(i), 200, 200, 85, 140, 1, 250, 185, 0.9 if i < 200 else 0.4)
    w = a.show_ride_summary(ride.compute(rec.samples, rec.start))
    print("summary dfa tile:", a._summary_values.get("Ø DFA α1") or a._summary_values.get("Avg DFA α1"), flush=True)
    w.destroy(); a._summary_win = a._summary_state = None
at(37, summary_dfa)
def dfa_view_check():
    ov = a.overlay
    js = json.loads(urllib.request.urlopen("http://127.0.0.1:18686/m/testkey/api/state", timeout=3).read())
    print("web dfa:", js.get("dfa_show"), js.get("dfa_text"), js.get("dfa_zone_name"), js.get("dfa_color"),
          "| web rx:", js.get("rx"), flush=True)
    print("overlay fonts: level", ov.lbl_level.cget("font"), "dfa", ov.lbl_dfa.cget("font"), flush=True)
    print("tree rx:", [a.tree.item(i, "values")[4] for i in a.tree.get_children()], flush=True)
    print("chart dfa points:", sum(1 for r in a.history if r[3] is not None), flush=True)
    a.cfg.overlay_dfa_bg = True; ov.update(force=True)
    print("tint bg:", ov.win.cget("bg"), ov.lbl_dfa.cget("fg"), ov.lbl_dfa.cget("text"), flush=True)
    a.cfg.overlay_dfa_bg = False; ov.update(force=True)
    print("untint bg:", ov.win.cget("bg"), ov.lbl_dfa.cget("fg"), flush=True)
at(36, dfa_view_check)
def na_check():
    a.dfa_alpha = None; st = overlay.overlay_state(a); print("na:", st["dfa"], flush=True)
at(41.5, na_check)
for s in (12, 20, 30, 40, 50): at(s, lambda s=s: rep(f"t={s}"))
def theme():
    a.theme_var.set("dark"); a.on_theme(); print("rebuild ok, overlay win:", bool(a.overlay.win) if hasattr(a.overlay, "win") else "?")
at(42, theme)
def stop(): a.on_run_toggle()
at(55, stop)
at(58, lambda: print("ride window:", [w.title() for w in root.winfo_children() if isinstance(w, tk.Toplevel)]))
at(60, a._on_close)
root.mainloop(); print("seen", seen); print("tk errors:", len(errs))
