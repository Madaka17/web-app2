// Tile layers for each base map. A base map is one or more layers shown together.
export const ESRI_ATTRIBUTION = 'Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community';
export const ESRI_IMAGERY = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
export const BASE_LAYERS = {
  hybrid: [
    { url: ESRI_IMAGERY, attribution: ESRI_ATTRIBUTION },
    { url: 'https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', attribution: ESRI_ATTRIBUTION },
  ],
  satellite: [{ url: ESRI_IMAGERY, attribution: ESRI_ATTRIBUTION }],
  street: [{ url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }],
  terrain: [{ url: 'https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png', maxNativeZoom: 17, attribution:'Map data &copy; OpenStreetMap contributors, SRTM | Map style &copy; <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)' }],
};

/** Where the map opens. */
export const DEFAULT_CENTER = { lat: 13.752, lng: 100.52 };
