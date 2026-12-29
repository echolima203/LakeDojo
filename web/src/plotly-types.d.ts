declare module "plotly.js-strict-dist-min" {
  export type Figure = {
    data?: { type?: string }[];
    layout?: Record<string, unknown>;
  };
  const Plotly: {
    newPlot(place: HTMLElement, data: Figure["data"], layout: Figure["layout"], config: object): Promise<unknown>;
    purge(place: HTMLElement): void;
  };
  export default Plotly;
}

interface Window {
  PlotlyGeoAssets?: { lakedojo?: boolean; topojson: object };
}
