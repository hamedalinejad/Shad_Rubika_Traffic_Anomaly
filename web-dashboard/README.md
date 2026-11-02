# Web dashboard

Build:

```bat
cd web-dashboard
npm ci
npm run build
```

Run (serves `dist/` + API):

```bat
python run_dashboard.py --host 0.0.0.0 --port 8765
```

Formal UI pages: Series, Baseline, Rules, Evaluations, System Status.
Fonts: see `public/fonts/README.md`.
