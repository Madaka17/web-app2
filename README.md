# web-app2

The OpenPlot map frontend. The main page is a map of Bangkok and the ring
provinces with two kinds of pins:

- **Land mode (บ้านมือสอง):** current resale listings, one pin each.
- **Future mode (โครงการ):** real projects, one pin each.

Click a pin, or click an empty spot on the map, and a price panel opens beside
the map. For a pin, the panel shows an estimated asking price and how far the
listing's asking price sits above or below that estimate. For an empty spot,
it shows the estimate for a property you describe. On a phone the panel opens
as a bottom sheet.

Prices are **asking-price estimates**, built from scraped listings. They are
not official appraisals and should not be used as one.

## Coverage

Bangkok and the ring provinces only. Clicks outside that area get an
out-of-coverage notice and no price, and no request is sent to the model.

## Model service

Price predictions come from a CatBoost + LightGBM + XGBoost ensemble trained on
scraped asking prices (dotproperty, ddproperty, hipflat, baania), each priced
against comparable listings in the same project and within 1–2 km. Test R² 0.856 and MdAPE 12.6% when the location is a map click; R² 0.734 from the sub-district list alone. Single-price estimates are shown only where the measured median error is ≤ 10% (condos today); other estimates are shown as a range.

See [ml/README.md](ml/README.md) for accuracy figures, what the model does and
does not use, and how to retrain.

### Running the app

```bash
npm install
npm run dev
```

`npm run dev` also starts the model API (http://127.0.0.1:3030, reached through
the dev server at `/api`). It only starts when `ml/models/ensemble.joblib`
exists. The API takes up to a minute to load the model, so price requests fail
for a short time after startup until it is ready. The API is started
with `ml/.venv/Scripts/python.exe` on Windows or `ml/.venv/bin/python` when
those exist, and otherwise with `python` on your PATH on Windows or `python3` elsewhere.

To run the API on its own:

```bash
cd ml && .venv/bin/python api.py     # Windows: .venv\Scripts\python api.py
```

## Public site (Cloudflare Tunnel)

The site is also served publicly at https://openplot.bkksmartstreet.com from this PC,
through the Cloudflare Tunnel named `openplot`. The site is only up while this PC is on
and the tunnel is running; if the PC is off, the site is down. To start it, run
`deploy\start-public.cmd`. It builds the site and opens three windows: `openplot-api`
(the model API), `openplot-web` (the preview server on port 4173) and `openplot-tunnel`
(the tunnel). Keep all three open. The API takes about a minute to load the model, so
price requests fail until it is ready.

### Python packages for the API

The API (`ml/api.py`) and the data scripts need the packages in
`ml/requirements.txt`. The versions are pinned because `ml/models/ensemble.joblib`
may not load with others. They need Python 3.12 or newer. Create the environment
before the first `npm run dev`:

```bash
python3 -m venv ml/.venv                         # Windows: python -m venv ml\.venv
ml/.venv/bin/pip install -r ml/requirements.txt  # Windows: ml\.venv\Scripts\pip install -r ml\requirements.txt
```

On macOS, also run `brew install libomp`. LightGBM and XGBoost need it. macOS setup has not been tested yet.

The Python tests, the tuning scripts and the scrapers need `ml/requirements-dev.txt`, which includes the file above.
Tests that read the scraped CSVs in `Data/` are skipped when those files are missing.

### Hosting the API separately

The frontend calls `VITE_API_URL` when it is set, and `/api` otherwise. To use
an API hosted elsewhere, set `VITE_API_URL` to its base URL at build time.

## Map data

The map reads two static files from `public/`:

- `public/listings.json` for the land-mode pins.
- `public/projects.json` for the future-mode pins.

Rebuild them from the repo root:

```bash
python Data/build_map_listings.py    # fetches current listings from baania
python Data/build_map_projects.py    # reads ml/models/projects.json
```

`build_map_listings.py` needs network access to baania. `build_map_projects.py`
only reads files already in the repo, so run `ml/projects.py` first if
`ml/models/projects.json` is out of date.

## Map tiles and attribution

The map uses these tile providers. All are keyless. Each one is attributed on the map.

- **Satellite:** Esri World Imagery, with Esri World Boundaries and Places as
  the label layer.
- **Street:** OpenStreetMap.
- **Terrain:** OpenTopoMap.
- **3D view buildings:** OpenFreeMap (`https://tiles.openfreemap.org/planet`,
  OpenMapTiles and OpenStreetMap data). Its attribution is shown on the 3D map.

For a public production site, check each provider's usage terms before launch.
The OpenStreetMap tile servers are not for heavy production use, so a busy
public site should move to a tile host it has agreed terms with.

## 3D view

`/map?view=3d` opens the map in 3D: building shapes from OpenFreeMap, one column
per screen cell of listings (height = median asking price per sqm), and a red
column at the target that shows the live estimate. Its solid part reaches the
estimate and its translucent part reaches the upper bound. Drag the red pin to
move the target. The toggle button on the map switches views and updates the
query string. Measuring is 2D only, so turning it on returns to 2D. Browsers without WebGL 2 fall back to 2D with a message.

The 3D view loads MapLibre GL when it opens, so the 2D page does not download it.

`npm run map:terminal` shows the same map inside a truecolor terminal, with the
app already running. It needs Node 22 or newer and Google Chrome (set `CHROME` to
use another Chromium). The keys are listed at the bottom of the screen.

## Template pages

The `/privacy-policy` and `/terms-of-service` pages still show the template's
invented sample content. It is not real. Replace it before this site goes
public.

## Price growth index

The "future price" section reads `src/data/priceGrowth.json`, built from the Bank of Thailand residential price index for Bangkok and vicinities via BIS. Refresh it once a quarter, after BIS publishes new data, from the repo root with `python -I Data/fetch_price_index.py`. The script needs network access to data.bis.org, and it exits without touching the file if a series is missing, has a gap, or is too short. The land series ends in 2024-12, so the panel says so when the index is more than a year old.

How the price is moved: today's estimate times the median of the latest 60 N-year changes gives the middle. The lowest and highest N-year change since 2008 give the index range, which is combined with today's 80% range in quadrature on the log scale (`src/lib/forecast.ts`).

`--backtest` forecasts each past month from the months before it. Results on the data of 2026-12-24, for the index alone:

| type | real change inside the range, 1 / 2 / 3 years | middle too high by, 1 / 2 / 3 years |
|---|---|---|
| condo | 98% / 88% / 84% | 1.3% / 3.7% / 8.0% |
| house | 100% / 92% / 89% | 1.2% / 2.1% / 2.2% |
| townhouse | 99% / 97% / 100% | 1.4% / 2.7% / 4.8% |
| land | 97% / 76% / 82% | 1.5% / 3.6% / 7.5% |

The history has only one long upswing and no crash like 1997, so these figures say little about a severe downturn.

## Development

```bash
npm run dev        # vite, plus the model API
npm run typecheck
npm run lint
npm test           # vitest
npm run build      # writes dist/, including listings.json and projects.json
```
