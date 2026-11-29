# Bundled libraries

Served from our own site, never from a CDN. To update: `npm pack <package>@<version>`,
copy the file named below out of the tarball, and check a report with charts
in the browser (`tools/reports_web/serve.py --mock`).

| File | Package | Version | Licence | From the package |
|---|---|---|---|---|
| `vega.min.js` | vega | 6.4.0 | BSD-3-Clause | `build/vega.min.js` |
| `vega-lite.min.js` | vega-lite | 6.5.0 | BSD-3-Clause | `build/vega-lite.min.js` |
| `vega-interpreter.js` | vega-interpreter | 2.3.2 | BSD-3-Clause | `build/vega-interpreter.js`, changed as below |

The `sourceMappingURL` line is removed from the two minified files (the maps
are not shipped).

`vega-interpreter` is published only as an ES module, and the chart worker
loads plain scripts. `vega-interpreter.js` here is the package's file with its
one `import` (three helpers from vega-util, which the `vega` global also has)
and its one `export` replaced, wrapped in a function that adds
`vega.expressionInterpreter`. Nothing else is touched.

The fonts in `../fonts` are Sofia Sans from `@fontsource-variable/sofia-sans`
5.3.0 (SIL Open Font License 1.1, `../fonts/OFL.txt`): the cyrillic,
cyrillic-ext, latin and latin-ext subsets, upright and italic.
