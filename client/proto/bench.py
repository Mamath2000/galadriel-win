"""Mesure du défilement d'une grille de photos dans Chromium sans écran (prototype J0 de GalWin, homelab#505).

    python3 bench.py --url http://127.0.0.1:8765/#/tag/1 --target 20000 --label virtuelle

Charge la grille, la fait défiler jusqu'à ce que `--target` photos aient été demandées au moteur, puis mesure :
nombre d'éléments dans la page, mémoire JavaScript, et fluidité d'un défilement continu (durée des images, tâches longues).
Chromium sans GPU sur 2 cœurs est pessimiste en valeur absolue : seule la comparaison entre deux versions a un sens.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request

from playwright.sync_api import sync_playwright

INIT = """
window.__long = [];
new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__long.push(e.duration); })
  .observe({ entryTypes: ['longtask'] });
"""

SCROLL = """
async (steps) => {
  window.__long.length = 0;
  window.scrollTo(0, 0);
  await new Promise((r) => setTimeout(r, 300));
  const frames = [];
  let last = performance.now();
  await new Promise((resolve) => {
    let n = 0;
    function f(t) {
      frames.push(t - last); last = t;
      window.scrollBy(0, 900);
      if (++n < steps) requestAnimationFrame(f); else resolve();
    }
    requestAnimationFrame(f);
  });
  frames.shift();
  frames.sort((a, b) => a - b);
  const q = (p) => frames[Math.min(frames.length - 1, Math.floor(frames.length * p))];
  return { frames: frames.length, p50: q(0.5), p95: q(0.95), max: frames[frames.length - 1],
           over50: frames.filter((x) => x > 50).length, longTasks: window.__long.length,
           longMs: window.__long.reduce((a, b) => a + b, 0) };
}
"""


def served(base: str) -> int:
    with urllib.request.urlopen(base + "/__bench/stats", timeout=10) as r:
        return json.load(r)["served_max"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--target", type=int, required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--steps", type=int, default=240)
    a = ap.parse_args()
    base = a.url.split("/#")[0]

    with sync_playwright() as p:
        b = p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            args=["--no-sandbox", "--disable-gpu", "--enable-precise-memory-info"],
        )
        page = b.new_context(viewport={"width": 1600, "height": 900}).new_page()
        page.add_init_script(INIT)
        page.goto(a.url)
        page.wait_for_selector(".tile", timeout=30000)

        t0, reached, last, last_change = time.time(), False, 0, time.time()
        while time.time() - t0 < a.timeout:
            # Remonter puis redescendre : l'observateur de la suite de la liste ne réagit qu'à un changement
            # (sentinelle qui sort puis rentre dans l'écran), pas à un défilement déjà au bas de la page.
            page.evaluate("window.scrollTo(0, Math.max(0, document.documentElement.scrollHeight - 4000))")
            page.wait_for_timeout(60)
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(150)
            n = served(base)
            if n >= a.target:
                reached = True
                break
            if n != last:
                last, last_change = n, time.time()
            elif time.time() - last_change > 30:
                break  # plus rien ne se charge
        load_s = time.time() - t0
        page.wait_for_timeout(1500)

        cdp = page.context.new_cdp_session(page)
        heap = cdp.send("Runtime.getHeapUsage")["usedSize"] / 1e6
        info = page.evaluate(
            "({nodes: document.getElementsByTagName('*').length, tiles: document.querySelectorAll('.tile').length, height: document.documentElement.scrollHeight})"
        )
        res = page.evaluate(SCROLL, a.steps)
        out = {
            "label": a.label,
            "target": a.target,
            "reached": reached,
            "load_s": round(load_s, 1),
            "served": served(base),
            "heap_mb": round(heap),
            **info,
            **{k: (round(v, 1) if isinstance(v, float) else v) for k, v in res.items()},
        }
        print(json.dumps(out, ensure_ascii=False))
        b.close()


if __name__ == "__main__":
    main()
