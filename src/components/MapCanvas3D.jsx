import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { AttributionControl, Map as MapLibre, Marker, NavigationControl, setWorkerUrl } from 'maplibre-gl';
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import 'maplibre-gl/dist/maplibre-gl.css';
import { useLang } from '../i18n.jsx';
import { BASE_LAYERS } from '../lib/baseLayers';
import { estimateColumns, listingColumns, metersPerPixel } from '../lib/columns';

// MapLibre looks for its worker next to this chunk, where the build does not put it. Point it at the copied file.
setWorkerUrl(maplibreWorkerUrl);

const OPENFREEMAP_ATTRIBUTION = '<a href="https://openfreemap.org">OpenFreeMap</a> <a href="https://www.openmaptiles.org/">&copy; OpenMapTiles</a> Data from <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';
const EMPTY = { type: 'FeatureCollection', features: [] };
const CLICK_ZOOM_STOP = 17;
// Longer than the live debounce plus a typical 0.1-0.2 s prediction, so a price lands before the next pick aborts it.
const PICK_INTERVAL_MS = 350;
const ANIMATION_MS = 600;

// The building source is added after 'style.load', so a slow OpenFreeMap does not hold up the base map and columns.
const BUILDINGS_SOURCE = { type: 'vector', url: 'https://tiles.openfreemap.org/planet', attribution: OPENFREEMAP_ATTRIBUTION };
const BUILDINGS_LAYER = {
  id: 'buildings', type: 'fill-extrusion', source: 'buildings', 'source-layer': 'building', minzoom: 13,
  paint: {
    'fill-extrusion-color': '#d9d9d9',
    'fill-extrusion-height': ['coalesce', ['get', 'render_height'], 6],
    'fill-extrusion-base': ['coalesce', ['get', 'render_min_height'], 0],
    'fill-extrusion-opacity': 0.75,
  },
};

const STYLE = {
  version: 8,
  sources: {
    listings: { type: 'geojson', data: EMPTY },
    estimate: { type: 'geojson', data: EMPTY },
  },
  layers: [
    { id: 'background', type: 'background', paint: { 'background-color': '#2d3324' } },
    {
      id: 'listings', type: 'fill-extrusion', source: 'listings',
      paint: { 'fill-extrusion-color': ['get', 'color'], 'fill-extrusion-height': ['get', 'height'], 'fill-extrusion-base': 0, 'fill-extrusion-opacity': 0.9 },
    },
    {
      id: 'estimate-solid', type: 'fill-extrusion', source: 'estimate', filter: ['==', ['get', 'part'], 'solid'],
      paint: { 'fill-extrusion-color': '#d32f2f', 'fill-extrusion-height': ['get', 'height'], 'fill-extrusion-base': ['get', 'base'], 'fill-extrusion-opacity': 1 },
    },
    {
      id: 'estimate-range', type: 'fill-extrusion', source: 'estimate', filter: ['==', ['get', 'part'], 'range'],
      paint: { 'fill-extrusion-color': '#d32f2f', 'fill-extrusion-height': ['get', 'height'], 'fill-extrusion-base': ['get', 'base'], 'fill-extrusion-opacity': 0.35 },
    },
  ],
};

// Swaps the raster base layers under the buildings. Returns the layers now shown.
function swapBase(map, baseMap, previous) {
  previous.forEach((_, i) => {
    map.removeLayer(`base-${i}`);
    map.removeSource(`base-${i}`);
  });
  const layers = BASE_LAYERS[baseMap] ?? BASE_LAYERS.hybrid;
  layers.forEach(({ url, attribution, maxNativeZoom }, i) => {
    const tiles = url.includes('{s}') ? ['a', 'b', 'c'].map((s) => url.replace('{s}', s)) : [url];
    map.addSource(`base-${i}`, { type: 'raster', tiles, tileSize: 256, attribution, maxzoom: maxNativeZoom ?? 18 });
    map.addLayer({ id: `base-${i}`, type: 'raster', source: `base-${i}` }, 'buildings');
  });
  return layers;
}

const MapCanvas3D = forwardRef(function MapCanvas3D({ points, baseMap, focus, viewRef, target, prediction, onPick, onSelectPoint, onUnsupported, colorBy = 'type' }, ref) {
  const { t } = useLang();
  const box = useRef(null);
  const mapRef = useRef(null);
  const loadedRef = useRef(false);
  const baseRef = useRef([]);
  const baseMapRef = useRef(baseMap);
  const pointsRef = useRef(points);
  const colorByRef = useRef(colorBy);
  const cellsRef = useRef([]);
  const targetRef = useRef(target);
  const predictionRef = useRef(prediction);
  // The estimate values on screen. They move toward the prediction over ANIMATION_MS.
  const shownRef = useRef(null);
  const frameRef = useRef(0);
  const markerRef = useRef(null);
  const tagRef = useRef(null);
  const draggingRef = useRef(false);
  const lastPickRef = useRef(0);
  const callbacksRef = useRef({ onPick, onSelectPoint, onUnsupported });
  callbacksRef.current = { onPick, onSelectPoint, onUnsupported };
  const [unsupported, setUnsupported] = useState(false);

  // Reads the refs and draws the current state on the map. Safe to call before the style loads.
  const draw = () => {
    const map = mapRef.current;
    if (!map || !loadedRef.current) return;
    const tgt = targetRef.current;
    const pred = predictionRef.current;
    const shown = shownRef.current;
    const data = tgt && pred && shown
      ? estimateColumns(tgt, { ...pred, predictedPrice: shown.predictedPrice, upperBound: shown.upperBound }, metersPerPixel(tgt.lat, map.getZoom()))
      : EMPTY;
    map.getSource('estimate').setData(data);
  };

  const refreshListings = () => {
    const map = mapRef.current;
    if (!map || !loadedRef.current) return;
    const { collection, cells } = listingColumns(pointsRef.current, map.getCenter().lat, map.getZoom(), colorByRef.current);
    cellsRef.current = cells;
    map.getSource('listings').setData(collection);
  };

  // Places the target pin and its label, then redraws the estimate.
  const sync = () => {
    const map = mapRef.current;
    if (!map || !loadedRef.current) return;
    const tgt = targetRef.current;
    if (!tgt) {
      markerRef.current?.remove();
      markerRef.current = null;
    } else {
      if (!markerRef.current) createMarker(map);
      if (!draggingRef.current) markerRef.current.setLngLat([tgt.lng, tgt.lat]);
    }
    if (tagRef.current) {
      tagRef.current.textContent = predictionRef.current?.label ?? '';
      tagRef.current.hidden = !predictionRef.current;
    }
    draw();
  };

  const createMarker = (map) => {
    const el = document.createElement('div');
    el.className = 'map3d-pin';
    const tag = document.createElement('span');
    tag.className = 'map3d-label';
    const dot = document.createElement('span');
    dot.className = 'map3d-dot';
    el.append(tag, dot);
    const marker = new Marker({ element: el, anchor: 'bottom', draggable: true })
      .setLngLat([targetRef.current.lng, targetRef.current.lat])
      .addTo(map);
    marker.on('dragstart', () => { draggingRef.current = true; });
    marker.on('drag', () => {
      const { lat, lng } = marker.getLngLat();
      targetRef.current = { lat, lng };
      draw();
      const now = performance.now();
      if (now - lastPickRef.current < PICK_INTERVAL_MS) return;
      lastPickRef.current = now;
      callbacksRef.current.onPick?.(lat, lng, true);
    });
    marker.on('dragend', () => {
      draggingRef.current = false;
      const { lat, lng } = marker.getLngLat();
      callbacksRef.current.onPick?.(lat, lng);
    });
    markerRef.current = marker;
    tagRef.current = tag;
  };

  // Leaflet zoom is one more than MapLibre zoom; callers pass Leaflet zoom.
  const flyLeaflet = (latlng, zoom) => {
    const map = mapRef.current;
    if (!map) return;
    const [lat, lng] = latlng;
    map.flyTo({ center: [lng, lat], zoom: zoom == null ? map.getZoom() : zoom - 1, duration: 800 });
  };

  useImperativeHandle(ref, () => ({
    zoomIn: () => mapRef.current?.zoomIn(),
    zoomOut: () => mapRef.current?.zoomOut(),
    flyTo: (latlng, zoom) => flyLeaflet(latlng, zoom),
    locate: (onFail) => {
      if (!mapRef.current) return;
      if (!navigator.geolocation) {
        onFail();
        return;
      }
      navigator.geolocation.getCurrentPosition((pos) => flyLeaflet([pos.coords.latitude, pos.coords.longitude], 14), onFail);
    },
  }));

  useEffect(() => {
    let map;
    const view = viewRef.current;
    try {
      if (!document.createElement('canvas').getContext('webgl2')) throw new Error('WebGL 2 is not available');
      map = new MapLibre({
        container: box.current,
        style: STYLE,
        center: view ? [view.lng, view.lat] : [100.52, 13.752],
        zoom: view ? view.zoom - 1 : 12.5,
        pitch: 60,
        bearing: -20,
        maxPitch: 75,
        canvasContextAttributes: { antialias: true },
        attributionControl: false,
      });
    } catch {
      setUnsupported(true);
      callbacksRef.current.onUnsupported?.();
      return undefined;
    }
    mapRef.current = map;
    // Folded to an (i) button once the map moves, so the stats cards do not cover the credits.
    map.addControl(new AttributionControl({ compact: true }), 'bottom-right');
    map.addControl(new NavigationControl({ visualizePitch: true }), 'top-left');
    const observer = new ResizeObserver(() => map.resize());
    observer.observe(box.current);

    map.on('style.load', () => {
      map.addSource('buildings', BUILDINGS_SOURCE);
      map.addLayer(BUILDINGS_LAYER, 'listings');
      loadedRef.current = true;
      baseRef.current = swapBase(map, baseMapRef.current, []);
      refreshListings();
      sync();
    });
    map.on('moveend', () => {
      const { lat, lng } = map.getCenter();
      viewRef.current = { ...viewRef.current, lat, lng, zoom: map.getZoom() + 1 };
    });
    map.on('zoomend', () => {
      refreshListings();
      draw();
    });
    map.on('mouseenter', 'listings', () => { map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', 'listings', () => { map.getCanvas().style.cursor = ''; });
    map.on('click', (event) => {
      // The pin, its label and the estimate column stand for the target already picked.
      if (event.originalEvent.target.closest?.('.map3d-pin')) return;
      if (map.queryRenderedFeatures(event.point, { layers: ['estimate-solid', 'estimate-range'] }).length) return;
      const [hit] = map.queryRenderedFeatures(event.point, { layers: ['listings'] });
      if (hit) {
        const cell = cellsRef.current[hit.properties.id];
        if (!cell) return;
        if (cell.items.length === 1 || map.getZoom() >= CLICK_ZOOM_STOP) {
          callbacksRef.current.onSelectPoint?.(cell.items[0]);
          return;
        }
        map.flyTo({ center: [cell.lng, cell.lat], zoom: map.getZoom() + 2 });
        return;
      }
      callbacksRef.current.onPick?.(event.lngLat.lat, event.lngLat.lng);
    });

    return () => {
      observer.disconnect();
      cancelAnimationFrame(frameRef.current);
      markerRef.current?.remove();
      markerRef.current = null;
      map.remove();
      mapRef.current = null;
      loadedRef.current = false;
    };
    // The map is created once. Later changes arrive through the effects below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    baseMapRef.current = baseMap;
    const map = mapRef.current;
    if (map && loadedRef.current) baseRef.current = swapBase(map, baseMap, baseRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [baseMap]);

  useEffect(() => {
    pointsRef.current = points;
    colorByRef.current = colorBy;
    refreshListings();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [points, colorBy]);

  useEffect(() => {
    // While dragging, the pin is ahead of the target prop.
    if (!draggingRef.current) targetRef.current = target;
    sync();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target]);

  useEffect(() => {
    predictionRef.current = prediction;
    if (!prediction) {
      shownRef.current = null;
      sync();
      return undefined;
    }
    const from = shownRef.current ?? { predictedPrice: 0, upperBound: 0 };
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    const start = performance.now();
    const step = () => {
      const k = reduceMotion ? 1 : Math.min(1, (performance.now() - start) / ANIMATION_MS);
      const ease = 1 - (1 - k) ** 3;
      shownRef.current = {
        predictedPrice: from.predictedPrice + (prediction.predictedPrice - from.predictedPrice) * ease,
        upperBound: from.upperBound + (prediction.upperBound - from.upperBound) * ease,
      };
      draw();
      if (k < 1) frameRef.current = requestAnimationFrame(step);
    };
    sync();
    frameRef.current = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frameRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prediction]);

  useEffect(() => {
    if (!focus || !mapRef.current || viewRef.current?.focus === focus) return;
    viewRef.current = { ...viewRef.current, focus };
    mapRef.current.jumpTo({ center: [focus.lng, focus.lat], zoom: 14 });
  }, [focus, viewRef]);

  if (unsupported) return null;
  return <div ref={box} role="application" aria-label={t('map3dLabel')} tabIndex={0} style={{ height: '100%', width: '100%' }} />;
});

export default MapCanvas3D;
