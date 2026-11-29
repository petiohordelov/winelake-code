// Winelake Reports, the page (docs/project AI_REPORTS_BUILD_PLAN, Task 6).
//
// One static page. It signs the user in through Cognito (which sends them to
// Identity Center), then talks straight to the agent on AgentCore Runtime with
// the user's token: `chat` answers as a stream of events, the other actions
// (list, open, delete, export) with one JSON object (src/reports_agent/app.py).
//
// Rules this file keeps:
//   * every text the user sees comes from texts.bg.js (T), none is written here;
//   * nothing the agent writes is set as HTML: chat answers go through
//     parseMarkdown and become DOM nodes, a report goes into the locked frame
//     (report.mjs), where no script can run and nothing can be fetched;
//   * no inline script or style, so the page runs under a strict CSP.

import {
  base64Url, csvText, fileName, fillMarkers, formatDate, isNumericCell, markerCodes, parseMarkdown, sseParser, tokenClaims, xlsxBytes,
} from "./lib.mjs";
import { FRAME_SHELL, renderReport } from "./report.mjs";

const T = window.TEXTS;
const CONFIG = window.REPORTS_CONFIG || {};

const SESSION_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id";
const KEY_REFRESH = "reports.refresh";
const KEY_PKCE = "reports.pkce";
const KEY_NOTICE = "reports.notice";

const INVOKE_URL = CONFIG.invoke_url ||
  `https://bedrock-agentcore.${CONFIG.region}.amazonaws.com/runtimes/${encodeURIComponent(CONFIG.runtime_arn || "")}/invocations?qualifier=DEFAULT`;
const REDIRECT_URI = CONFIG.redirect_uri || `${location.origin}/`;
// One runtime session per open page: AgentCore keeps a container warm for it.
// (The conversation itself lives in the store, not in the container.)
const RUNTIME_SESSION = `${crypto.randomUUID()}-${crypto.randomUUID().slice(0, 8)}`;

const LOGO = "img/logo-winelake.webp";

const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, key) => values[key] ?? "");

// --- small DOM helper ----------------------------------------------------------

function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// --- sign-in -------------------------------------------------------------------

class AppError extends Error {
  constructor(text, code) {
    super(text);
    this.code = code;
  }
}

const auth = { access: null, refresh: null, email: "", expires: 0 };

function storage(key, value) {
  try {
    if (value === undefined) return sessionStorage.getItem(key);
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, value);
  } catch {
    // a browser with storage switched off: the user signs in again after a reload
  }
  return null;
}

function setTokens(data) {
  auth.access = data.access_token;
  if (data.refresh_token) {
    auth.refresh = data.refresh_token;
    storage(KEY_REFRESH, data.refresh_token);
  }
  const claims = tokenClaims(auth.access);
  auth.email = claims.email || claims.username || "";
  auth.expires = claims.exp || 0;
}

function clearTokens() {
  auth.access = null;
  auth.refresh = null;
  auth.expires = 0;
  storage(KEY_REFRESH, null);
}

async function tokenRequest(params) {
  const response = await fetch(`${CONFIG.hosted_domain}/oauth2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ client_id: CONFIG.client_id, ...params }),
  });
  if (!response.ok) throw new AppError(T.signIn.failed);
  return response.json();
}

// The code flow with PKCE. identity_provider sends the user straight to
// Identity Center; they never see a Cognito form.
async function startSignIn() {
  if (CONFIG.mock) {
    setTokens({ access_token: mockToken(), refresh_token: "mock" });
    return showApp();
  }
  const verifier = base64Url(crypto.getRandomValues(new Uint8Array(48)));
  const state = base64Url(crypto.getRandomValues(new Uint8Array(16)));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  storage(KEY_PKCE, JSON.stringify({ verifier, state }));
  const query = new URLSearchParams({
    response_type: "code",
    client_id: CONFIG.client_id,
    redirect_uri: REDIRECT_URI,
    scope: "openid email",
    identity_provider: CONFIG.identity_provider || "IdentityCenter",
    state,
    code_challenge: base64Url(new Uint8Array(digest)),
    code_challenge_method: "S256",
  });
  location.assign(`${CONFIG.hosted_domain}/oauth2/authorize?${query}`);
}

async function finishSignIn(code, state) {
  const saved = JSON.parse(storage(KEY_PKCE) || "{}");
  storage(KEY_PKCE, null);
  if (!saved.verifier || saved.state !== state) throw new AppError(T.signIn.failed);
  setTokens(await tokenRequest({
    grant_type: "authorization_code", code, redirect_uri: REDIRECT_URI, code_verifier: saved.verifier,
  }));
}

let refreshing = null;

async function refreshTokens() {
  if (CONFIG.mock && auth.refresh) return setTokens({ access_token: mockToken() });
  if (!auth.refresh) throw new AppError(T.signIn.expired);
  // one refresh at a time, however many calls are waiting for it
  refreshing ||= tokenRequest({ grant_type: "refresh_token", refresh_token: auth.refresh })
    .then(setTokens)
    .finally(() => { refreshing = null; });
  return refreshing;
}

async function accessToken() {
  if (!auth.access || auth.expires - 60 < Date.now() / 1000) {
    try {
      await refreshTokens();
    } catch {
      sessionExpired();
      throw new AppError(T.signIn.expired);
    }
  }
  return auth.access;
}

function sessionExpired() {
  clearTokens();
  showSignIn(T.signIn.expired);
}

async function signOut() {
  const refresh = auth.refresh;
  clearTokens();
  if (CONFIG.mock) return showSignIn(T.signIn.signedOut);
  storage(KEY_NOTICE, T.signIn.signedOut);
  try {
    await fetch(`${CONFIG.hosted_domain}/oauth2/revoke`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ client_id: CONFIG.client_id, token: refresh || "" }),
    });
  } catch {
    // the token dies by itself in twelve hours
  }
  const query = new URLSearchParams({ client_id: CONFIG.client_id, logout_uri: REDIRECT_URI });
  location.assign(`${CONFIG.hosted_domain}/logout?${query}`);
}

function mockToken() {
  const part = (value) => base64Url(new TextEncoder().encode(JSON.stringify(value)));
  return `${part({ alg: "none" })}.${part({ email: "demo@winelake.example", exp: Math.floor(Date.now() / 1000) + 3600 })}.mock`;
}

// --- the agent -----------------------------------------------------------------

async function post(body, accept) {
  for (let attempt = 0; ; attempt += 1) {
    const token = await accessToken();
    let response;
    try {
      response = await fetch(INVOKE_URL, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
          Accept: accept,
          [SESSION_HEADER]: RUNTIME_SESSION,
        },
        body: JSON.stringify(body),
      });
    } catch {
      throw new AppError(T.errors.network);
    }
    if (response.status === 401 && attempt === 0) {
      auth.expires = 0; // the runtime no longer takes this token: get a new one and try once more
      continue;
    }
    if (response.status === 401) {
      sessionExpired();
      throw new AppError(T.signIn.expired);
    }
    if (!response.ok) throw new AppError(response.status === 429 ? T.errors.tooMany : T.errors.service);
    return response;
  }
}

// The agent answers 200 also when it refuses, with {error, code}: AgentCore
// replaces the body of any other status with its own English message.
async function readJson(response) {
  let data;
  try {
    data = await response.json();
  } catch {
    throw new AppError(T.errors.service);
  }
  if (data && data.error) throw new AppError(data.error, data.code);
  return data;
}

const action = async (body) => readJson(await post(body, "application/json"));

const errorText = (error) => (error instanceof AppError ? error.message : T.errors.generic);

// --- state ---------------------------------------------------------------------

const state = {
  conversations: [],
  reports: [],
  listsFailed: false,
  listsLoaded: false,
  conversationId: crypto.randomUUID(),
  messages: [], // {role, text, reports: [{id, title, report?}], status, pending, error}
  busy: false,
  view: "chat", // "chat" | "report"
  report: null,
  frame: null,
  reportCache: new Map(),
  // Names by reference (lib.mjs): what the agent returned for the codes on
  // screen. In memory only: gone with the tab, never in storage.
  names: {},
  namesAsked: new Map(), // "conversation:<id>" | "report:<id>" -> codes already asked for there
};

const ui = {}; // the nodes that are painted again: built once in showApp

// --- sign-in screen --------------------------------------------------------------

function showSignIn(notice) {
  document.body.className = "signed-out";
  const button = h("button", { class: "primary big", type: "button" }, T.signIn.button);
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = T.signIn.working;
    try {
      await startSignIn();
    } catch (error) {
      showSignIn(errorText(error));
    }
  });
  document.getElementById("app").replaceChildren(
    h("main", { class: "signin" },
      h("img", { class: "logo", src: LOGO, alt: T.app.logoAlt, width: "500", height: "341" }),
      h("h1", null, T.signIn.title),
      notice && h("p", { class: "notice", role: "status" }, notice),
      h("p", { class: "lead" }, T.signIn.lead),
      h("p", null, T.signIn.next),
      button,
    ),
  );
  button.focus();
}

// --- the app shell ---------------------------------------------------------------

function showApp() {
  document.body.className = "signed-in";
  ui.conversations = h("ul", { class: "list" });
  ui.reports = h("ul", { class: "list" });
  ui.main = h("main", { class: "main" });

  const side = h("aside", { class: "side" },
    h("p", { class: "brand" }, h("img", { src: LOGO, alt: T.app.logoAlt, width: "500", height: "341" }), h("span", null, T.app.name)),
    h("button", { class: "new", type: "button", onclick: newConversation }, h("span", { "aria-hidden": "true" }, "+ "), T.side.newConversation),
    h("nav", { class: "lists" },
      h("h2", null, T.side.conversations), ui.conversations,
      h("h2", null, T.side.reports), ui.reports,
      h("p", { class: "retention" }, T.side.retention),
    ),
    // How much of the month's limit is used: a bar and a line, always in view above the account.
    (ui.usage = h("div", { class: "usage", hidden: "" },
      h("p", { class: "usage-title" }, h("span", null, T.side.usageTitle), (ui.usagePercent = h("strong", null, ""))),
      (ui.usageBar = h("progress", { max: "100", value: "0", "aria-label": T.side.usageTitle })),
      (ui.usageText = h("p", { class: "usage-text" }, "")),
    )),
    h("div", { class: "account" },
      h("span", { class: "email", title: auth.email }, auth.email),
      h("button", { type: "button", onclick: signOut }, T.side.signOut),
    ),
  );
  const menu = h("button", {
    class: "menu", type: "button", "aria-label": T.app.menu,
    onclick: () => document.body.classList.toggle("side-open"),
  }, "☰");
  document.getElementById("app").replaceChildren(h("div", { class: "shell" }, side, menu, ui.main));

  paintLists();
  paintMain();
  loadLists();
}

// --- the lists on the left -------------------------------------------------------

async function loadLists() {
  try {
    const data = await action({ action: "list" });
    state.conversations = data.conversations || [];
    state.reports = data.reports || [];
    state.usage = data.usage || null;
    state.listsFailed = false;
  } catch (error) {
    state.listsFailed = errorText(error);
  }
  paintLists();
  paintUsage();
  paintReportCards();
}

// How much of the month's limit is used (the agent counts it; no limit, no line).
function paintUsage() {
  const usage = state.usage;
  const shown = Boolean(usage && typeof usage.percent === "number");
  ui.usage.hidden = !shown;
  if (!shown) return;
  const near = !usage.over && usage.percent >= 80;
  ui.usage.className = usage.over ? "usage over" : near ? "usage near" : "usage";
  ui.usagePercent.textContent = `${Math.min(usage.percent, 100)} %`;
  ui.usageBar.value = Math.min(usage.percent, 100);
  ui.usageText.textContent = usage.over ? T.side.usageOver
    : fill(near ? T.side.usageNear : T.side.usage, { percent: String(usage.percent) });
}

function expiryLine(item) {
  if (!item.expires_on) return null;
  const text = fill(item.expiring_soon ? T.side.expiringSoon : T.side.expiresOn, { date: formatDate(item.expires_on) });
  return h("span", { class: item.expiring_soon ? "meta soon" : "meta" }, text);
}

function listItem(kind, item, selected) {
  const open = h("button", { class: "open", type: "button", "aria-current": selected ? "true" : null },
    h("span", { class: "title" }, named(item.title || "")),
    expiryLine(item),
    kind === "report" && item.personal_data && h("span", { class: "meta" }, T.side.personalData),
  );
  open.addEventListener("click", () => {
    document.body.classList.remove("side-open");
    if (kind === "report") openReport({ id: item.id, title: item.title });
    else openConversation(item.id);
  });
  const remove = h("button", {
    class: "remove", type: "button",
    "aria-label": `${kind === "report" ? T.side.deleteReport : T.side.deleteConversation}: ${item.title}`,
    title: kind === "report" ? T.side.deleteReport : T.side.deleteConversation,
    onclick: () => removeItem(kind, item),
  }, "×");
  return h("li", { class: selected ? "selected" : null }, open, remove);
}

function paintLists() {
  if (!ui.conversations) return;
  if (state.listsFailed) {
    const retry = h("button", { class: "link", type: "button", onclick: loadLists }, T.side.retry);
    ui.conversations.replaceChildren(h("li", { class: "empty" }, `${T.side.listFailed} ${state.listsFailed} `, retry));
    ui.reports.replaceChildren();
    return;
  }
  ui.conversations.replaceChildren(...(state.conversations.length
    ? state.conversations.map((item) => listItem("conversation", item, state.view === "chat" && item.id === state.conversationId))
    : [h("li", { class: "empty" }, T.side.noConversations)]));
  ui.reports.replaceChildren(...(state.reports.length
    ? state.reports.map((item) => listItem("report", item, state.view === "report" && state.report && item.id === state.report.id))
    : [h("li", { class: "empty" }, T.side.noReports)]));
}

// --- dialogs ---------------------------------------------------------------------

function dialog({ title, body, confirm, cancel, danger }) {
  return new Promise((resolve) => {
    const box = h("dialog", { class: "dialog" });
    const done = (answer) => {
      box.close();
      box.remove();
      resolve(answer);
    };
    box.append(
      h("h2", null, title),
      ...body,
      h("div", { class: "buttons" },
        h("button", { type: "button", onclick: () => done(false) }, cancel),
        h("button", { type: "button", class: danger ? "danger" : "primary", onclick: () => done(true) }, confirm),
      ),
    );
    box.addEventListener("cancel", (event) => {
      event.preventDefault();
      done(false);
    });
    document.body.append(box);
    box.showModal();
  });
}

async function removeItem(kind, item) {
  const report = kind === "report";
  const title = named(item.title || "");
  const yes = await dialog({
    title: report ? T.confirm.deleteReportTitle : T.confirm.deleteConversationTitle,
    body: [h("p", null, fill(report ? T.confirm.deleteReportText : T.confirm.deleteConversationText, { title }))],
    confirm: T.confirm.remove,
    cancel: T.confirm.cancel,
    danger: true,
  });
  if (!yes) return;
  try {
    await action({ action: "delete", kind, id: item.id });
  } catch (error) {
    await dialog({ title: T.confirm.deleteFailed, body: [h("p", null, errorText(error))], confirm: T.side.retry, cancel: T.confirm.cancel })
      && removeItem(kind, item);
    return;
  }
  if (report) {
    state.reportCache.delete(item.id);
    state.reports = state.reports.filter((other) => other.id !== item.id);
    if (state.view === "report" && state.report && state.report.id === item.id) {
      state.view = "chat";
      state.report = null;
    }
  } else {
    state.conversations = state.conversations.filter((other) => other.id !== item.id);
    if (item.id === state.conversationId) {
      state.conversationId = crypto.randomUUID();
      state.messages = [];
      state.view = "chat";
    }
  }
  paintLists();
  paintMain();
  loadLists();
}

// --- names by reference -----------------------------------------------------------

const named = (text) => fillMarkers(text, T.report.contractor, state.names);

// Asks the agent for the names behind the markers in `value` (the messages of
// a conversation, or a report). It answers only a member of the personal-data
// group who confirmed in that conversation; for everyone else, and when it
// fails, the codes simply stay. Each code is asked once per place.
async function loadNames(where, value) {
  const key = where.report_id ? `report:${where.report_id}` : `conversation:${where.conversation_id}`;
  const asked = state.namesAsked.get(key) || new Set();
  const codes = [...markerCodes(value)].filter((code) => !asked.has(code) && !Object.hasOwn(state.names, code));
  if (!codes.length) return;
  state.namesAsked.set(key, new Set([...asked, ...codes]));
  let found;
  try {
    found = (await action({ action: "names", codes: codes.slice(0, 500), ...where })).names || {};
  } catch {
    return; // not allowed, not confirmed, or it failed: the codes stay
  }
  if (!Object.keys(found).length) return;
  Object.assign(state.names, found);
  paintLists();
  if (!state.busy || state.view === "report") paintMain();
}

function loadConversationNames() {
  const id = state.conversationId;
  return loadNames({ conversation_id: id }, state.messages.map((message) => [message.text, message.reports]));
}

// The agent asked for names (request_personal_data). The user decides; the
// decision goes back as the next message of the conversation, and the consent
// itself is recorded by the agent (the `confirm_personal_data` action).
async function askPersonalData(reason) {
  const allowed = await dialog({
    title: T.personal.title,
    body: [h("p", null, T.personal.lead), h("p", { class: "reason" }, reason), h("p", { class: "note" }, T.personal.note)],
    confirm: T.personal.allow,
    cancel: T.personal.refuse,
  });
  if (!allowed) return ask(T.personal.refusedMessage);
  try {
    await action({ action: "confirm_personal_data", conversation_id: state.conversationId, reason });
  } catch (error) {
    state.messages.push({ role: "assistant", text: "", reports: [], error: errorText(error) });
    return paintMain();
  }
  state.namesAsked.delete(`conversation:${state.conversationId}`); // what was refused a minute ago is allowed now
  return ask(T.personal.allowedMessage);
}

// --- the conversation ------------------------------------------------------------

function newConversation() {
  if (state.busy) return;
  document.body.classList.remove("side-open");
  state.conversationId = crypto.randomUUID();
  state.messages = [];
  state.view = "chat";
  paintLists();
  paintMain();
}

async function openConversation(id) {
  if (state.busy) return;
  state.view = "chat";
  if (id !== state.conversationId || !state.messages.length) {
    state.conversationId = id;
    state.messages = [{ role: "assistant", text: "", reports: [], status: T.app.loading, pending: true }];
    paintLists();
    paintMain();
    try {
      const data = await action({ action: "open", kind: "conversation", id });
      if (state.conversationId !== id) return;
      state.messages = (data.messages || []).map((message) => ({
        role: message.role, text: message.text || "", reports: message.reports || [],
      }));
    } catch (error) {
      if (state.conversationId !== id) return;
      state.messages = [{ role: "assistant", text: "", reports: [], error: `${T.chat.openFailed} ${errorText(error)}` }];
    }
  }
  paintLists();
  paintMain();
  loadConversationNames();
}

function inlineNodes(inline) {
  return inline.map((piece) => {
    const text = named(piece.text);
    if (piece.t === "b") return h("strong", null, text);
    if (piece.t === "i") return h("em", null, text);
    if (piece.t === "code") return h("code", null, text);
    return text;
  });
}

function markdownNodes(text) {
  return parseMarkdown(text).map((block) => {
    if (block.type === "h") return h(`h${Math.min(block.level + 2, 5)}`, null, inlineNodes(block.inline));
    if (block.type === "code") return h("pre", null, h("code", null, block.text));
    if (block.type === "ul" || block.type === "ol") {
      return h(block.type, null, block.items.map((item) => h("li", null, inlineNodes(item))));
    }
    if (block.type === "table") {
      const right = (cell, column) => block.align[column] === "right" || isNumericCell(cell);
      return h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, block.head.map((cell, column) =>
          h("th", { class: block.align[column] === "right" ? "num" : null }, inlineNodes(cell))))),
        h("tbody", null, block.rows.map((row) => h("tr", null, row.map((cell, column) =>
          h("td", { class: right(cell, column) ? "num" : null }, inlineNodes(cell)))))),
      ));
    }
    return h("p", null, inlineNodes(block.inline));
  });
}

function reportCard(entry) {
  const listed = entry.id ? state.reports.find((item) => item.id === entry.id) : null;
  const full = entry.report || (entry.id && state.reportCache.get(entry.id)) || null;
  const known = listed || full;
  const gone = entry.id && !known && !state.listsFailed && state.listsLoaded;
  const title = named(entry.title || (known && known.title) || "");

  const facts = [];
  if (gone) facts.push(T.report.deleted);
  else if (!entry.id) facts.push(T.report.notSaved);
  else if (known) {
    if (known.data_as_of) facts.push(fill(T.report.dataAsOf, { date: formatDate(known.data_as_of) }));
    if (known.expires_on) facts.push(fill(known.expiring_soon ? T.side.expiringSoon : T.side.expiresOn, { date: formatDate(known.expires_on) }));
  }
  const card = h("div", { class: gone ? "report-card gone" : "report-card", "data-report": entry.id || "" },
    h("div", { class: "about" }, h("span", { class: "title" }, title), h("span", { class: "meta" }, facts.join(" · "))),
  );
  if (!gone) card.append(h("button", { type: "button", class: "primary", onclick: () => openReport(entry) }, T.report.open, h("span", { "aria-hidden": "true" }, " →")));
  return card;
}

function paintMessage(message) {
  const body = [];
  if (message.role === "user") {
    body.push(h("p", null, message.text));
  } else {
    const text = message.text.replace(/^\s+/, "");
    if (text) body.push(...markdownNodes(text));
    for (const entry of message.reports || []) body.push(reportCard(entry));
    if (message.pending) body.push(h("p", { class: "status", role: "status" }, h("span", { class: "dot", "aria-hidden": "true" }), message.status || T.chat.thinking));
    if (message.error) body.push(h("p", { class: "error", role: "alert" }, message.error));
  }
  const node = h("article", { class: `message ${message.role}` },
    h("h3", { class: "who" }, message.role === "user" ? T.chat.you : T.chat.assistant),
    h("div", { class: "body" }, body),
  );
  if (message.node && message.node.isConnected) message.node.replaceWith(node);
  message.node = node;
  return node;
}

// Cards of reports that were deleted, or whose list arrived later, are painted again.
function paintReportCards() {
  state.listsLoaded = !state.listsFailed;
  if (state.view !== "chat") return;
  for (const message of state.messages) {
    if (message.reports && message.reports.length && message.node && message.node.isConnected) paintMessage(message);
  }
}

function nearBottom() {
  const box = ui.scroll;
  return !box || box.scrollHeight - box.scrollTop - box.clientHeight < 120;
}

function toBottom() {
  if (ui.scroll) ui.scroll.scrollTop = ui.scroll.scrollHeight;
}

function paintChat() {
  const input = h("textarea", { rows: "1", placeholder: T.chat.placeholder, "aria-label": T.chat.placeholder, maxlength: "8000" });
  const send = h("button", { class: "primary send", type: "submit" }, T.chat.send);
  const form = h("form", { class: "composer" }, h("div", { class: "field" }, input, send), h("p", { class: "hint" }, T.chat.hint));
  const grow = () => {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 220)}px`;
  };
  const submit = () => {
    const text = input.value.trim();
    if (!text || state.busy) return;
    input.value = "";
    grow();
    ask(text);
  };
  input.addEventListener("input", grow);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });
  ui.input = input;
  ui.send = send;

  let content;
  if (state.messages.length) {
    content = h("div", { class: "messages" }, state.messages.map(paintMessage));
  } else {
    content = h("div", { class: "welcome" },
      h("h1", null, T.chat.emptyTitle),
      h("p", null, T.chat.emptyLead),
      h("ul", { class: "examples" }, T.chat.examples.map((example) =>
        h("li", null, h("button", { type: "button", onclick: () => ask(example) }, example)))),
    );
  }
  ui.scroll = h("div", { class: "scroll" }, content);
  ui.main.replaceChildren(h("section", { class: "chat" }, ui.scroll, form));
  paintBusy();
  toBottom();
  input.focus();
}

function paintBusy() {
  if (ui.send) ui.send.disabled = state.busy;
}

async function ask(text) {
  if (state.busy) return;
  state.busy = true;
  state.view = "chat";
  const answer = { role: "assistant", text: "", reports: [], status: T.chat.thinking, pending: true };
  state.messages.push({ role: "user", text }, answer);
  paintMain();

  let finished = false;
  let personal = null;
  let waiting = false;
  const repaint = () => {
    if (waiting) return;
    waiting = true;
    requestAnimationFrame(() => {
      waiting = false;
      const follow = nearBottom();
      paintMessage(answer);
      if (follow) toBottom();
    });
  };
  const onEvent = (event) => {
    if (event.type === "status") answer.status = event.text;
    else if (event.type === "text") answer.text += event.text;
    else if (event.type === "text_reset") answer.text = "";
    else if (event.type === "report") {
      const report = event.report;
      if (report.id) state.reportCache.set(report.id, report);
      answer.reports.push({ id: report.id, title: report.title, report });
    } else if (event.type === "personal_data_request") personal = event.reason;
    else if (event.type === "error") answer.error = event.text;
    else if (event.type === "done") finished = true;
    repaint();
  };

  try {
    const response = await post({ action: "chat", message: text, conversation_id: state.conversationId }, "text/event-stream");
    if ((response.headers.get("Content-Type") || "").includes("application/json")) {
      await readJson(response); // a refusal before the stream began: throws with the agent's text
      finished = true;
    } else {
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      const feed = sseParser(onEvent);
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        feed(decoder.decode(value, { stream: true }));
      }
      feed("\n\n");
    }
    if (!finished) answer.error = T.chat.interrupted;
  } catch (error) {
    answer.error = error instanceof AppError ? error.message : T.chat.interrupted;
  }

  answer.pending = false;
  state.busy = false;
  if (state.view === "chat") {
    const follow = nearBottom();
    paintMessage(answer);
    if (follow) toBottom();
    paintBusy();
  }
  loadLists();
  if (personal && !answer.error) askPersonalData(personal);
  else loadConversationNames();
}

// --- a report --------------------------------------------------------------------

async function openReport(entry) {
  let report = entry.report || (entry.id && state.reportCache.get(entry.id));
  if (!report) {
    try {
      report = await action({ action: "open", kind: "report", id: entry.id });
      state.reportCache.set(report.id, report);
    } catch (error) {
      await dialog({ title: T.report.openFailed, body: [h("p", null, errorText(error))], confirm: T.side.retry, cancel: T.confirm.cancel })
        && openReport(entry);
      return;
    }
  }
  state.view = "report";
  state.report = report;
  paintLists();
  paintMain();
  // A saved report made with personal data shows names to its owner whenever
  // it is opened; one just made in this conversation, by the conversation.
  if (report.personal_data && report.id) loadNames({ report_id: report.id }, report);
  else loadNames({ conversation_id: state.conversationId }, report);
}

function backToChat() {
  const listed = state.report && state.reports.find((item) => item.id === state.report.id);
  const from = (listed && listed.conversation_id) || state.conversationId;
  state.view = "chat";
  state.report = null;
  if (from !== state.conversationId && !state.busy) return openConversation(from);
  paintLists();
  paintMain();
}

function logExport(format) {
  if (state.report && state.report.id) action({ action: "export", id: state.report.id, format }).catch(() => {});
}

// Prints the frame, not the page: only the report reaches the paper (print.css).
function printReport() {
  if (!state.frame) return;
  state.frame.contentWindow.focus();
  state.frame.contentWindow.print();
  logExport("pdf");
}

// The report's tables as a file: "xlsx" is a real Excel workbook (one sheet
// per table, numbers and dates as Excel's own), "csv" one text file.
function downloadData(format) {
  const report = state.report;
  if (!report.data || !report.data.length) {
    dialog({ title: T.report.download, body: [h("p", null, T.report.noData)], confirm: T.report.back, cancel: T.confirm.cancel })
      .then((back) => back && backToChat());
    return;
  }
  const tables = report.data.map((table) => ({
    name: named(table.name),
    columns: table.columns.map((column) => named(column)),
    rows: table.rows.map((row) => row.map((cell) => (typeof cell === "string" ? named(cell) : cell))),
  }));
  const blob = format === "xlsx"
    ? new Blob([xlsxBytes(tables, { ...T.format, sheet: T.report.sheet })], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" })
    : new Blob([csvText(tables, T.format)], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = h("a", { href: url, download: fileName(named(report.title), format) });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  logExport(format);
}

function paintReport() {
  const report = state.report;
  // sandbox without allow-scripts: nothing inside the frame can run. This page
  // fills it (report.mjs) and reads its height; the page's CSP holds in it too.
  const frame = h("iframe", {
    class: "report-frame", sandbox: "allow-same-origin allow-modals", srcdoc: FRAME_SHELL,
    title: `${T.report.frameTitle}: ${named(report.title)}`,
  });
  state.frame = frame;
  frame.addEventListener("load", () => {
    if (state.frame !== frame) return;
    const doc = frame.contentDocument;
    const fit = () => { frame.style.height = `${doc.documentElement.scrollHeight + 2}px`; };
    new ResizeObserver(fit).observe(doc.body);
    renderReport(doc, report, { ...T.report, names: state.names, format: T.format, logo: LOGO, logoAlt: T.app.logoAlt }).then(fit);
    fit();
  });
  const facts = [];
  if (report.expires_on) facts.push(fill(T.report.expiresOn, { date: formatDate(report.expires_on) }));
  if (!report.id) facts.push(T.report.notSaved);
  ui.main.replaceChildren(h("section", { class: "report" },
    h("div", { class: "toolbar" },
      h("button", { type: "button", class: "link back", onclick: backToChat }, h("span", { "aria-hidden": "true" }, "← "), T.report.back),
      h("span", { class: "meta" }, facts.join(" · ")),
      h("button", { type: "button", onclick: printReport }, T.report.print),
      h("button", { type: "button", onclick: () => downloadData("xlsx") }, T.report.downloadExcel),
      h("button", { type: "button", onclick: () => downloadData("csv") }, T.report.downloadCsv),
      report.id && h("button", { type: "button", class: "danger-text", onclick: () => removeItem("report", report) }, T.report.remove),
    ),
    h("div", { class: "scroll" }, frame),
  ));
}

function paintMain() {
  state.frame = null;
  if (state.view === "report" && state.report) paintReport();
  else paintChat();
}

// --- start -----------------------------------------------------------------------

async function start() {
  document.title = T.app.name;
  const notice = storage(KEY_NOTICE);
  storage(KEY_NOTICE, null);
  const query = new URLSearchParams(location.search);
  auth.refresh = storage(KEY_REFRESH);

  if (query.has("code") || query.has("error")) {
    history.replaceState(null, "", location.pathname === "/callback" ? "/" : location.pathname);
    try {
      if (!query.has("code")) throw new AppError(T.signIn.failed);
      await finishSignIn(query.get("code"), query.get("state"));
      return showApp();
    } catch {
      return showSignIn(T.signIn.failed);
    }
  }
  if (auth.refresh) {
    try {
      await refreshTokens();
      return showApp();
    } catch {
      clearTokens();
      return showSignIn(T.signIn.expired);
    }
  }
  return showSignIn(notice);
}

start();
