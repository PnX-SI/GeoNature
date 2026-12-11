import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Map, GeoJSON, FeatureGroup, Marker } from 'leaflet';
import { Subject, Observable } from 'rxjs';
import { find } from 'lodash';

import * as L from 'leaflet';
import 'leaflet.markercluster';
import 'leaflet.control.layers.tree';
import { CommonService } from '../service/common.service';
import { CustomMarkerIcon } from '@geonature_common/map/marker/marker.component';
import { ConfigService } from '@geonature/services/config.service';

@Injectable()
export class MapService {
  public map: Map;
  public baseMaps: any;
  public marker: Marker;
  public editingMarker = true;
  public leafletDrawFeatureGroup: FeatureGroup;
  public fileLayerFeatureGroup: FeatureGroup;
  // object {'zoom': int, 'center': {lat:int, lng: 'int}} in order to keep map extend between windows
  public currentExtend: any;
  // boolean to control if we delete filelyaer layer when leaflet draw start
  public fileLayerEditionMode = false;
  public modalContent: any;
  private _geojsonCoord = new Subject<any>();
  public gettingGeojson$: Observable<any> = this._geojsonCoord.asObservable();
  private _isEditingMarker = new Subject<boolean>();
  public isMarkerEditing$: Observable<any> = this._isEditingMarker.asObservable();
  public layerGroup: any;
  public layerControl: L.Control.Layers.Tree;
  // REF_LAYERS tree
  public overlayTreeRef: any[] = [];
  // Leaflet reference for external module
  public L = L;

  selectedStyle = {
    color: '#ff0000',
    weight: 3,
  };

  originStyle = {
    color: '#3388ff',
    fill: false,
    fillOpacity: 0.2,
    weight: 3,
  };

  searchStyle = {
    color: 'green',
  };

  constructor(
    private _httpClient: HttpClient,
    private _commonService: CommonService,
    public config: ConfigService
  ) {
    this.fileLayerFeatureGroup = new L.FeatureGroup();
  }

  getAreas = (params) => {
    let queryString: HttpParams = new HttpParams();
    for (let key in params) {
      queryString = queryString.set(key, params[key]);
    }

    return this._httpClient.get<any>(`${this.config.API_ENDPOINT}/geo/areas`, {
      params: queryString,
    });
  };

  setMap(map) {
    this.map = map;
  }

  getMap() {
    return this.map;
  }

  initializeLeafletDrawFeatureGroup() {
    this.leafletDrawFeatureGroup = new L.FeatureGroup();
    this.map.addLayer(this.leafletDrawFeatureGroup);
  }

  initializefileLayerFeatureGroup() {
    this.map.addLayer(this.fileLayerFeatureGroup);
  }

  setGeojsonCoord(geojsonCoord) {
    this._geojsonCoord.next(geojsonCoord);
  }

  zoomOnMarker(geom, zoomLevel = 15) {
    // Kept zoomLevel for retro-compatibility
    if (!geom) return;
    const tempLayer = L.geoJSON(geom);
    if (tempLayer.getLayers().length === 0) return;
    this.zoomOnSelectedLayer(this.map, tempLayer);
  }

  zoomOnSelectedLayer(map, layer) {
    const tempFeatureGroup = new L.FeatureGroup();
    tempFeatureGroup.addLayer(layer);
    map.fitBounds(tempFeatureGroup.getBounds());
  }

  fitToGeometry() {
    const layers = this.leafletDrawFeatureGroup?.getLayers();
    if (layers && layers.length > 0) this.zoomOnSelectedLayer(this.map, layers[0]);
  }

  /**
   * Function who disable marker editing (click event and control) mode via an observable
   * @param isEditing : boolean
   */
  setEditingMarker(isEditing: boolean): void {
    this._isEditingMarker.next(isEditing);
  }

  // ***** UTILS *****
  addCustomLegend(position, id, logoUrl?, func?) {
    const LayerControl = L.Control.extend({
      options: {
        position: position,
      },
      onAdd: (map) => {
        const customLegend = L.DomUtil.create(
          'div',
          'leaflet-bar leaflet-control leaflet-control-custom'
        );
        customLegend.id = id;
        customLegend.style.width = '34px';
        customLegend.style.height = '34px';
        customLegend.style.lineHeight = '30px';
        customLegend.style.backgroundColor = 'white';
        customLegend.style.cursor = 'pointer';
        customLegend.style.border = '2px solid rgba(0,0,0,0.2)';
        customLegend.style.backgroundImage = logoUrl;
        customLegend.style.backgroundRepeat = 'no-repeat';
        customLegend.style.backgroundPosition = '7px';
        customLegend.onclick = () => {
          if (func) {
            func();
          }
        };
        return customLegend;
      },
    });
    return LayerControl;
  }

  addSearchBar() {
    const control = L.Control.extend({
      options: {
        position: 'topright',
      },
      onAdd: (map) => {
        const customLegend = L.DomUtil.create(
          'input',
          'leaflet-bar leaflet-control leaflet-control-custom'
        );
        return customLegend;
      },
    });
    return control;
  }

  createMarker(x, y, isDraggable) {
    return L.marker([y, x], {
      icon: new CustomMarkerIcon(),
      draggable: isDraggable,
    });
  }

  lineStyle(color = '#3388ff', weight = 3) {
    return {
      color: color || '#3388ff',
      weight: weight || 3,
    };
  }

  defaultStyle(color = '#3388ff', fill = true, fillOpacity = 0.2, weight = 3) {
    return {
      color: color,
      fill: fill,
      fillOpacity: fillOpacity,
      weight: weight,
    };
  }

  createGeojson(geojson, asCluster: boolean, onEachFeature?, style?): GeoJSON {
    const geojsonLayer = L.geoJSON(geojson?.features || geojson, {
      style: (feature) => {
        switch (feature.geometry.type) {
          // No color nor opacity for linestrings
          case 'LineString':
            return style || this.lineStyle();
          default:
            return style || this.defaultStyle();
        }
      },
      pointToLayer: (feature, latlng) => {
        return L.circleMarker(latlng);
      },
      onEachFeature: onEachFeature,
    });
    if (asCluster) {
      return (L as any).markerClusterGroup().addLayer(geojsonLayer);
    }
    return geojsonLayer;
  }

  /**
   * Create a geojson with adding layers following this order : polygon - line - point
   * Point are clickable even if they are beyond a polygon
   * the function add all geojsons in a FeatureGroup and add it to the map
   * @returns L.FeatureGroup
   */
  createOrderedGeojson(geojson, asCluster: boolean, onEachFeature?, style?): FeatureGroup {
    const features = geojson?.features || geojson;

    // Single loop to distribute features by geometry type
    const pointFeatures: any[] = [];
    const lineFeatures: any[] = [];
    const polygonFeatures: any[] = [];

    for (const feature of features) {
      const geometryType = feature.geometry?.type;
      switch (geometryType) {
        case 'Point':
        case 'MultiPoint':
          pointFeatures.push(feature);
          break;
        case 'LineString':
        case 'MultiLineString':
          lineFeatures.push(feature);
          break;
        case 'Polygon':
        case 'MultiPolygon':
          polygonFeatures.push(feature);
          break;
      }
    }

    // Helper function to create styled geojson layer
    const createStyledGeojson = (geoms) => {
      return L.geoJSON(geoms, {
        style: (feature) => {
          switch (feature.geometry.type) {
            case 'LineString':
            case 'MultiLineString':
              return style || this.lineStyle();
            default:
              return style || this.defaultStyle();
          }
        },
        pointToLayer: (feature, latlng) => {
          return L.circleMarker(latlng);
        },
        onEachFeature: onEachFeature,
      });
    };

    // Create the main feature group
    const featureGroup = new L.FeatureGroup();

    // Add layers in order: polygons → lines → points (so points are clickable and on top)
    // Polygons (bottom)
    if (polygonFeatures.length > 0) {
      const polygonLayer = createStyledGeojson(polygonFeatures);
      featureGroup.addLayer(polygonLayer);
    }

    // Lines (middle)
    if (lineFeatures.length > 0) {
      const lineLayer = createStyledGeojson(lineFeatures);
      featureGroup.addLayer(lineLayer);
    }

    // Points (top)
    if (pointFeatures.length > 0) {
      const pointLayer = createStyledGeojson(pointFeatures);
      if (asCluster) {
        const clusteredPoints = (L as any).markerClusterGroup().addLayer(pointLayer);
        featureGroup.addLayer(clusteredPoints);
      } else {
        featureGroup.addLayer(pointLayer);
      }
    }

    // Add to map
    this.map.addLayer(featureGroup);

    return featureGroup;
  }

  createWMS(layerCfg) {
    return L.tileLayer.wms(layerCfg.url, {
      ...layerCfg.params,
      crs: layerCfg.params?.crs ? L.CRS[layerCfg.params.crs.replace(':', '')] : null,
    });
  }

  removeAllLayers(map, featureGroup) {
    if (featureGroup) {
      featureGroup.eachLayer((layer) => {
        featureGroup.removeLayer(layer);
      });
    }
  }

  removeLayerFeatureGroups(featureGroups: Array<any>) {
    featureGroups.forEach((featureGroup) => {
      if (featureGroup) {
        featureGroup.eachLayer((layer) => {
          featureGroup.removeLayer(layer);
        });
      }
    });
  }

  /**
   * Convert a GeoJSON geometry into the corresponding Leaflet layer, using
   * L.GeoJSON.coordsToLatLngs for the coordinates -> LatLng conversion (so Multi*
   * variants of LineString/Polygon are supported the same way as simple ones).
   * The Point marker built here is a sane default (non-draggable, GeoNature icon);
   * callers needing custom marker behavior (draggable, popups, specific zoom handling, ...)
   * are free to build/configure their own marker instead of using this default.
   * @returns the created layer, or null if the geometry type isn't supported
   */
  geometryToLayer(geometry: any, isDraggable = false): L.Layer | null {
    if (geometry.type === 'Point') {
      return this.createMarker(geometry.coordinates[0], geometry.coordinates[1], isDraggable);
    }
    if (geometry.type === 'LineString' || geometry.type === 'MultiLineString') {
      const latLngs = L.GeoJSON.coordsToLatLngs(
        geometry.coordinates,
        geometry.type === 'LineString' ? 0 : 1
      );
      return L.polyline(latLngs);
    }
    if (geometry.type === 'Polygon' || geometry.type === 'MultiPolygon') {
      const latLngs = L.GeoJSON.coordsToLatLngs(
        geometry.coordinates,
        geometry.type === 'Polygon' ? 1 : 2
      );
      return L.polygon(latLngs);
    }
    return null;
  }

  loadGeometryOnMap(data, isDraggable) {
    if (data.geometry.type === 'Point') {
      this.marker = this.geometryToLayer(data.geometry, isDraggable) as L.Marker;
      // send observable
      let markerCoord = this.marker.getLatLng();
      let geojson = {
        geometry: { type: 'Point', coordinates: [markerCoord.lng, markerCoord.lat] },
      };
      this.setGeojsonCoord(geojson);
      this.marker.on('moveend', () => {
        if (this.map.getZoom() < this.config.MAPCONFIG.ZOOM_LEVEL_RELEVE) {
          this._commonService.translateToaster('warning', 'Map.Messages.ZoomWarning');
        } else {
          markerCoord = this.marker.getLatLng();
          geojson = {
            geometry: { type: 'Point', coordinates: [markerCoord.lng, markerCoord.lat] },
          };
          // send observable
          this.setGeojsonCoord(geojson);
        }
      });

      this.map.addLayer(this.marker);
      this.zoomOnSelectedLayer(this.map, this.marker);
    } else {
      const layer = this.geometryToLayer(data.geometry);
      if (!layer) {
        this._commonService.translateToaster(
          'error',
          `Le type de géométrie "${data.geometry.type}" n'est pas supporté.`
        );
        return;
      }
      this.leafletDrawFeatureGroup.addLayer(layer);
      this.map.fitBounds((layer as L.Polyline | L.Polygon).getBounds());
      // disable point event on the map
      this.setEditingMarker(false);
      // send observable
      let geojson = this.leafletDrawFeatureGroup.toGeoJSON();
      geojson = (geojson as any).features[0];
      this.setGeojsonCoord(geojson);
    }
  }

  /**
   * init layer by type and create empty layer for WFS and GeoJson
   * @param type  string
   * @returns
   */
  getLayerCreator = (type) =>
    find(
      [
        {
          geojson: (cfg) => this.createGeojson([], false, null, cfg?.style),
        },
        {
          wfs: (cfg) => this.createGeojson([], false, null, cfg?.style),
        },
        {
          wms: this.createWMS,
        },
        {
          area: (cfg) => this.createGeojson([], false, null, cfg?.style),
        },
      ],
      type
    )[type];

  /**
   * Method to custom controler.layers layers name with legend and name
   * @param title string
   * @param fill string
   * @param stroke string
   * @returns
   */
  getLegendBox({ title, fill, fillColor, fillOpacity, color, weight, dashArray, legendUrl }) {
    const label = `<span data-qa="title-overlay">${title}</span>`;
    if (!fillColor && !color && !legendUrl) {
      return label;
    }
    if (legendUrl) {
      // Boxed below the label: a GetLegendGraphic image carries its own class labels.
      // Drop the box with the img if the server has no legend.
      const box =
        'display:block;width:fit-content;margin:3px 0 3px 20px;padding:3px;' +
        'border:1px solid #ccc;border-radius:3px';
      return `${label}<span style="${box}"><img src="${legendUrl}" alt="" style="max-width:100%;display:block" onerror="this.parentNode.remove()"></span>`;
    }
    fillColor = fillColor || 'rgba(255,255,255)';
    // `fill: false` and `fillOpacity: 0` both mean "outline only" — keep them, hence ??
    fillOpacity = fill === false ? 0 : (fillOpacity ?? 1);
    color = color || 'grey';
    // Cap the stroke width in the legend
    weight = Math.min(weight || 1, 4);

    // Stroke and fill should appear in the 16x16 square
    const inset = weight / 2;
    const side = 16 - weight;
    let svgSquare = `<svg width="16" height="16" style="vertical-align:middle;margin-right:6px">
      <rect x="${inset}" y="${inset}" width="${side}" height="${side}" stroke-dasharray="${dashArray || 'none'}"
        style="fill:${fillColor};fill-opacity:${fillOpacity};stroke-width:${weight};stroke:${color}" />
    </svg>`;
    return `${svgSquare}${label}`;
  }

  /**
   * will create overlays layers -> L.control.layers.tree structure
   * @param map
   * @returns
   */
  createOverLayers(map) {
    this.overlayTreeRef = this.buildOverlayTree(
      map,
      false,
      JSON.parse(JSON.stringify(this.config.MAPCONFIG.REF_LAYERS))
    );
    return this.overlayTreeRef;
  }

  buildOverlayTree(map, activatedByGroup: boolean, entries): any[] {
    const nodes: any[] = [];
    (entries || []).forEach((lyr) => {
      if (lyr.type === 'group') {
        // An activated group (activate: true) forces its children on, unless a
        // child explicitly declares activate: false (or true).
        let childrenActivated: boolean;
        if (lyr.activate === true) {
          childrenActivated = true;
        } else if (lyr.activate === false) {
          childrenActivated = false;
        } else {
          childrenActivated = activatedByGroup;
        }
        const children = this.buildOverlayTree(map, childrenActivated, lyr.children);
        // skip empty groups
        if (!children.length) return;
        const color = lyr?.color;
        nodes.push({
          label: color ? `<span style="color:${color}">${lyr?.label || ''}</span>` : lyr?.label,
          selectAllCheckbox: true,
          // tree_params: forwarded as-is to the leaflet.control.layers.tree
          // node (e.g. { collapsed: true } to fold the group on load)
          ...lyr.tree_params,
          children,
        });
        return;
      }

      const layerLeaf = this.getLayerCreator(lyr.type)(lyr);
      // unsupported layer type -> skip it
      if (!layerLeaf) return;

      const title = lyr?.label || '';
      const style = lyr?.style || {};
      let legendUrl = '';
      // a leaf node in the tree
      layerLeaf.configId = lyr.code;
      if (layerLeaf?.options?.service === 'wms' && layerLeaf._url) {
        legendUrl = `${layerLeaf._url}?TRANSPARENT=TRUE&VERSION=1.3.0&REQUEST=GetLegendGraphic&LAYER=${layerLeaf.options.layers}&FORMAT=image%2Fpng&LEGEND_OPTIONS=forceLabels%3Aon%3BfontAntiAliasing%3Atrue`;
      }
      let label;
      if (this.config.MAPCONFIG?.REF_LAYERS_LEGEND) {
        label = this.getLegendBox({ title, ...style, legendUrl });
      } else {
        label = `<span data-qa="title-overlay">${title}</span>`;
      }
      // activate: undefined -> default (off, unless forced by an activated
      // group), activate: true -> on, activate: false -> off (even if forced)
      const activated = lyr.activate === true || (activatedByGroup && lyr.activate !== false);
      if (activated) {
        map.addLayer(layerLeaf);
        this.loadOverlay(layerLeaf);
      }
      nodes.push({ label, layer: layerLeaf });
    });
    return nodes;
  }

  /**
   * Add a dynamic overlay and refresh the layers tree
   * @param layer leaflet layer to add
   * @param name label displayed in the control
   */
  addOverlay(layer, name) {
    this.overlayTreeRef.push({ label: name, layer });
    if (this.layerControl?.setOverlayTree) {
      this.layerControl.setOverlayTree(this.overlayTreeRef as any);
    }
  }

  /**
   * Will load WFS and GeoJson only if empty and only on added to map event
   * @param overlay leaflet layer
   * @returns
   */
  loadOverlay(overlay) {
    let overlayer = overlay?.layer || overlay;
    const layerAdded = this.findRefLayerConfig(
      JSON.parse(JSON.stringify(this.config.MAPCONFIG.REF_LAYERS)),
      overlayer.configId
    );

    // If overlay definition is not in mapconfig
    if (!layerAdded) return;
    if (['wms'].includes(layerAdded.type) || overlayer.getLayers().length) return;

    // Load geojson file or WFS - application/json only
    if (['geojson', 'wfs'].includes(layerAdded.type)) {
      fetch(layerAdded.url)
        .then((response) => response.json())
        .then((data) => {
          overlayer.addData(data);
        });
    }

    // Load ref_geo data
    if (['area'].includes(layerAdded.type)) {
      let params = { type_code: layerAdded.code, format: 'geojson', ...layerAdded.params };
      this.getAreas(params).subscribe((res) => {
        let geojson = {
          type: 'FeatureCollection',
          name: layerAdded.label,
          features: res.map((r) => ({ ...r, geometry: r.geometry })),
        };
        overlayer.addData(geojson);
      });
    }
  }

  /**
   * Recursively find a REF_LAYERS entry (leaf layer config) by its `code`.
   * @param entries REF_LAYERS list (possibly nested with `type: "group"` nodes)
   * @param code the layer code to find
   */
  findRefLayerConfig(entries, code) {
    if (!entries) return null;
    for (const entry of entries) {
      if (entry && entry.code === code) return entry;
      if (entry && entry.type === 'group' && Array.isArray(entry.children)) {
        const found = this.findRefLayerConfig(entry.children, code);
        if (found) return found;
      }
    }
    return null;
  }
}
