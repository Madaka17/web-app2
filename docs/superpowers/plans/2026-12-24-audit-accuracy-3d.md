# Audit fixes, accuracy and the real-time 3D map

Branch: `feat/accuracy-3d`, from `feat/road-features`.

## Done means

- `npm run lint`, `npm run typecheck`, `npm test` and `npm run build` exit 0.
- Every `ml/test_*.py` passes, except tests that need fonts missing from the machine.
- Malformed API requests get a 4xx JSON error, never a 500.
- A model replaces the served one only if it beats it on validation first, and
  then on the locked October test rows and the fresh 2026-12-15 listings.
  Tests, folds and the scoring code are not changed to get there.
- `/map?view=3d` draws the listings and the live estimate in 3D in a real browser.

Limits: at most 6 validation variants, one read of the locked test.
Pushing, merging and deploying stay with the owner.

## Task A: audit fixes

Files: `ml/api.py`, `ml/test_api_validation.py` (new), `src/lib/priceForm.ts`,
`src/lib/__tests__/priceForm.test.ts`, `src/lib/__tests__/mapData.test.ts`,
type declarations needed by `npm run typecheck`.

1. `POST /api/predict`, `/api/explain`, `/api/plan/read`: a JSON body that is not
   an object returns 400.
2. `nUnits` or `year` of `Infinity` returns 400 (`int()` raises OverflowError).
3. `estate` that is not a string returns 400 (a list is unhashable).
4. `plan/read` with a non-string `mime` returns 400 `bad_image`.
5. `GET /api/nearby` with a non-finite or out-of-range `lat`/`lng` returns 400.
6. `/api/predict` and `/api/explain` refuse a point outside the coverage box the
   web app uses (`priceForm.ts` COVERAGE) with 400.
7. `app.config["MAX_CONTENT_LENGTH"]` of 16 MB (images are capped at 8 MB, base64 adds a third).
8. Picking a listing or project must not keep the bedrooms and bathrooms of the
   one picked before it. A click on an empty spot keeps what the user typed.
9. `npm run typecheck` exits 0.

## Task B: 3D map

Files: `package.json`, `src/lib/baseLayers.js` (moved from MapCanvas),
`src/lib/columns.ts` + test, `src/components/MapCanvas3D.jsx`,
`src/components/MapCanvas.jsx`, `src/components/PricePanel.jsx`,
`src/pages/MapPage.jsx`, `src/i18n.jsx`, `src/index.css`, `README.md`.

- MapLibre GL, loaded lazily. Base map tiles as in 2D, plus OpenFreeMap building shapes.
- One column per screen cell of listings; height is the median asking price per sqm.
- The estimate is a column at the target: solid to the estimate, translucent up to
  the upper bound. It animates to each new prediction.
- The target pin can be dragged; the estimate follows.
- `?view=3d` opens in 3D. No WebGL falls back to 2D with a message.

## Task C: model

Levers not tried before, screened on validation:
comparable tables from more folds, fit rows seen as the map click sees them, and
comparables weighted by distance and size.
