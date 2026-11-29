// Draws a report's charts, away from the page: a worker has no DOM, no
// storage and no access to the page's memory, so the Vega code that reads a
// chart description the model wrote never runs next to the user's token.
// It gets a Vega-Lite spec and gives back SVG text; the page checks that text
// before it puts it into the report (report.mjs).
//
// `ast` + the interpreter: Vega evaluates its expressions without
// `new Function`, which the page's CSP forbids.

importScripts("vendor/vega.min.js", "vendor/vega-lite.min.js", "vendor/vega-interpreter.js");

let fonts = null;

// Vega measures text to place labels; without the typeface it would measure
// a fallback one.
function loadFonts(faces) {
  if (!fonts) {
    fonts = Promise.all(faces.map(function (face) {
      const loaded = new FontFace(face.family, "url(" + face.url + ")", face.descriptors);
      self.fonts.add(loaded);
      return loaded.load();
    })).catch(function () {});
  }
  return fonts;
}

self.onmessage = async function (event) {
  const job = event.data;
  try {
    await loadFonts(job.fonts || []);
    vega.defaultLocale(job.locale.number, job.locale.time);
    const compiled = vegaLite.compile(job.spec, { config: job.config }).spec;
    const view = new vega.View(vega.parse(compiled, null, { ast: true }), {
      renderer: "none", expr: vega.expressionInterpreter,
    });
    const svg = await view.toSVG();
    view.finalize();
    self.postMessage({ id: job.id, svg: svg });
  } catch (error) {
    self.postMessage({ id: job.id, error: String(error && error.message || error) });
  }
};
