# The reports page

The page of Winelake Reports: one static site, no build step. Terraform uploads
every file here (except `*.md`) to the page's bucket and CloudFront serves it
(`terraform/services/reports/web.tf`). `config.js` is not in this folder:
Terraform writes it per environment (client id, sign-in domain, the agent's
runtime).

| File | What |
|---|---|
| `index.html`, `app.mjs`, `app.css` | sign-in, the lists on the left, the conversation, the toolbar above a report |
| `texts.bg.js` | every text the user sees. Nothing Bulgarian is written anywhere else, except the footer in `print.css` |
| `lib.mjs` | the parts that need no browser (dates, CSV, the Excel file, Markdown, the event stream); tested in `web/tests` |
| `report.mjs`, `report.css`, `print.css` | a report in its locked frame, on screen and on A4 |
| `chart-worker.js`, `vendor/` | the charts: Vega-Lite, run in a worker |
| `img/` | the winelake logo and the tab icon |
| `fonts/`, `fonts.css` | Sofia Sans, with the Bulgarian letterforms (`lang="bg"` switches them on) |

The batch trace and the work cards are fixed reports: the agent's own code
(`src/reports_agent/fixed_reports.py`) writes their HTML, with two classes the
model never uses: `page` (one work card, a new sheet on paper) and `facts`
(the short label/value table). Both are on the allow-list in `report.mjs`
and styled in `report.css` / `print.css`.

## How a report is kept harmless

A report is HTML and chart descriptions the model wrote, from data that came
out of the ERP. The page treats it as untrusted:

* it is shown in an `<iframe sandbox="allow-same-origin allow-modals">`. There
  is no `allow-scripts`, so nothing in that frame can run, ever;
* the page copies the model's HTML into the frame tag by tag through an
  allow-list (`report.mjs`), the same list the agent enforces in `make_report`;
* charts are drawn in a worker (`chart-worker.js`), which has no DOM, no
  storage and no access to the page's memory, so Vega never runs next to the
  user's token. The SVG it returns goes through an allow-list too;
* the page's Content-Security-Policy (web.tf) holds inside the frame and the
  worker: scripts and styles only from this site, no inline script, no eval,
  connections only to the agent and the sign-in.

## Run it locally

From the repo root:

    py -3.14 tools/reports_web/serve.py --mock

then open http://localhost:8765/. No AWS: the sign-in is one click and a fake
agent answers with invented numbers. Ask for „справка“ to get a report, write
„партида“ for a batch trace, „работна карта“ for work cards (these two need
`duckdb`), „име“ to get the personal-data question, „грешка“ for an error, „изчакване“
for a throttle.

Against the real dev agent (sign-in through Identity Center):

    py -3.14 tools/reports_web/serve.py --client-id <reports_web_client_id> --domain <reports_hosted_domain> --runtime-arn <reports_agent_runtime_arn>

Tests: `node --test web/tests/lib.test.mjs`.
