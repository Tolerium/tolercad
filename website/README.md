# TolerCAD Website

Astro + Tailwind static site for TolerCAD by Tolerium. Copy and verified benchmark figures stay in sync with the root `README.md`, `docs/WHITE_PAPER.md`, and offline/live evals.

## Stack

- **Astro 4** (static output, compressed HTML)
- **Tailwind CSS 3**

## Routes

| Path | Purpose |
|------|---------|
| `/` | Landing — deterministic CAD & manufacturing overview, workspace screenshot, founder contact |
| `/product` | Architecture diagram, DFM breakdown, CAD renders vs. physical PLA print photos, local & cloud install |
| `/benchmarks` | Verified offline & live benchmark tables, links to `docs/WHITE_PAPER.md` and `docs/AGENT_HANDOFF.md` |

## Develop

```bash
cd website
npm install
npm run dev
```

Build & smoke test:

```bash
npm run build
npm run preview
npm run test:smoke
```

## GitHub Pages

Workflow: `.github/workflows/deploy_website.yml` — builds on `website/**` pushes to `main` and publishes `website/dist` to GitHub Pages (`BASE_PATH=/tolercad/`).

## Active Assets

- `public/favicon.ico`, `public/favicon-16x16.png`, `public/favicon-32x32.png` — site favicons (orange "T")
- `public/apple-touch-icon.png`, `public/icon-192.png`, `public/icon-512.png`, `public/site.webmanifest` — touch and web-app icons
- `public/images/brand-mark.png` — header logo mark
- `public/images/og-card.png` — Open Graph / Twitter card image
- `public/images/architecture.svg` — system architecture diagram
- `public/images/toler-cad-workspace-parameters.png`, `public/images/toler-cad-dfm-breakdown.png` — product UI screenshots
- `public/images/t1_*.png`..`t3_*.png` and `public/images/prints/*_print.jpg` — benchmark CAD renders and physical print photos
