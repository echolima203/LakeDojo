import { useEffect, useRef, useState } from "react";
import shapes from "../../notebooks/in_app/maps.json?url";
import Plotly, { type Figure } from "plotly.js-strict-dist-min";
import { ErrorText } from "./ui";

/** Plotly looks here for the shapes of the countries before it asks the internet. */
async function giveShapes() {
  if (window.PlotlyGeoAssets?.lakedojo) return;
  const answer = await fetch(shapes);
  if (!answer.ok) throw new Error("The map could not be loaded. Open this page again.");
  const world: unknown = await answer.json();
  // The same shapes for every part of the world and every scale.
  window.PlotlyGeoAssets = { lakedojo: true, topojson: new Proxy({}, { get: () => world, set: () => true }) };
}

const hasCountries = ({ data, layout }: Figure) =>
  (data ?? []).some(({ type }) => type === "choropleth" || type === "scattergeo") ||
  Object.keys(layout ?? {}).some((key) => key.startsWith("geo"));
/** Maps with streets, whose pictures come from the internet. */
const hasStreets = ({ data }: Figure) => (data ?? []).some(({ type }) => /map(box)?$/.test(type ?? "") && !/heatmap$/.test(type ?? ""));

/** A figure that a Python cell made with Plotly. */
export default function PlotlyFigure({ figure }: { figure: Figure }) {
  const box = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const place = box.current!;
    let gone = false;
    (async () => {
      if (hasCountries(figure)) await giveShapes();
      if (gone) return;
      // Plotly changes what it gets, and the page keeps it.
      const { data, layout } = structuredClone(figure);
      const size = layout?.width ? {} : { autosize: true };
      await Plotly.newPlot(place, data ?? [], { ...layout, ...size }, { responsive: true, displaylogo: false });
    })().catch((e) => !gone && setError(e instanceof Error ? e.message : "Plotly can't draw this."));
    return () => {
      gone = true;
      Plotly.purge(place);
    };
  }, [figure]);
  return (
    <>
      <div ref={box} className="plotly-figure" />
      {hasStreets(figure) && (
        <p className="muted">
          The background of this map comes from the internet, which LakeDojo doesn't use. Countries work with choropleth
          and scatter_geo.
        </p>
      )}
      <ErrorText>{error}</ErrorText>
    </>
  );
}
