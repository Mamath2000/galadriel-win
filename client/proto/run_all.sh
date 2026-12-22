#!/bin/bash
# Mesures du prototype J0 : grille actuelle (base) contre grille virtualisée, à 5 000, 20 000 et 50 000 photos.
# usage : run_all.sh <dist-base> <dist-virtuelle>
cd "$(dirname "$0")"
run() { # dist label target
  python3 fake_engine.py --static "$1" --port 8765 --count 50000 --page 1000 & EP=$!
  sleep 5
  timeout 420 python3 bench.py --url "http://127.0.0.1:8765/#/tag/1" --target "$3" --label "$2" --timeout 300 2>&1 | tail -1
  kill $EP; wait $EP 2>/dev/null
}
for n in 5000 20000 50000; do run "$1" base $n; run "$2" virtuelle $n; done
