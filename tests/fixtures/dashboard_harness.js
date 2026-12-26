// Test harness for dashboard/dist/index.js (H5 WP3, WP4; H6 WP3). Runs the real file under Node with stand-ins
// for the Hermes plugin SDK and React, renders one view (scenario.view: Modules, Inbox, Report, Page,
// ModuleScreen or CoreScreen) from a scenario read on stdin, and prints what a test needs as JSON. No
// dependencies; no network.
// The stand-in React does not run effects or re-render: tests cover what a view shows for a given state
// and what a click sends, not the timing of real loads.
"use strict";
const fs = require("fs");
const vm = require("vm");

const scenario = JSON.parse(fs.readFileSync(0, "utf8"));
const queue = (scenario.state || []).slice(); // values the first useState calls return, in call order
const setCalls = []; // [index, value] for every state setter call
const fetches = []; // [url, options] for every request the page makes
const addresses = []; // [state, url] for every history.replaceState (H6 WP3: the module id in the address)
const copied = []; // every text written to the clipboard
let stateIndex = 0;

const React = {
  createElement(type, props) {
    const children = Array.prototype.slice.call(arguments, 2);
    return { type, props: props || {}, children };
  },
  useState(initial) {
    const index = stateIndex++;
    const value = queue.length ? queue.shift() : initial;
    return [value, (next) => { setCalls.push([index, next]); }];
  },
  useEffect() {},
  // a ref lives as long as the one render: clicks on that render share it, as they would share a real ref
  useRef(initial) { return { current: initial }; },
};
const registered = {};
// A failure is a message (a refusal: status 400) or {message, status}: the host's fetchJSON error carries the
// HTTP status, 0 for a network failure (Hermes 2026.7946.591.0, assets/api-*.js).
function failed(spec) {
  const error = new Error(typeof spec === "string" ? spec : spec.message);
  error.status = typeof spec === "string" ? 400 : spec.status;
  return error;
}
// scenario.replies: a URL's answer, or a list of answers given in turn (the last one repeats)
const replyCount = {};
function reply(url) {
  const given = (scenario.replies || {})[url];
  if (!Array.isArray(given)) return given || {};
  const n = replyCount[url] = (replyCount[url] || 0) + 1;
  return given[Math.min(n, given.length) - 1] || {};
}
const SDK = {
  React,
  fetchJSON(url, options) {
    fetches.push([url, options || null]);
    const failure = (scenario.failures || {})[url];
    const answer = failure ? Promise.reject(failed(failure)) : Promise.resolve(reply(url));
    // scenario.delays: a URL whose answer arrives this many milliseconds later (an answer still on its way)
    const delay = (scenario.delays || {})[url];
    return delay ? new Promise((done) => setTimeout(done, delay)).then(() => answer) : answer;
  },
};
if (scenario.hostConfirm) {
  // A stand-in for the host's ConfirmDialog with its props (open, title, description, confirmLabel,
  // cancelLabel, onConfirm, onCancel): it shows what the real one would and exposes the two buttons.
  SDK.components = {
    ConfirmDialog(props) {
      if (!props.open) return null;
      return React.createElement("div", { "data-sy": "host-confirm", "data-title": props.title, "data-description": props.description },
        React.createElement("button", { "data-sy": "host-confirm-yes", onClick: props.onConfirm }, props.confirmLabel || "Confirm"),
        React.createElement("button", { "data-sy": "host-confirm-no", onClick: props.onCancel }, props.cancelLabel || "Cancel"));
    },
  };
}
const location = Object.assign({ hash: "", pathname: "/signalbox", search: "?profile=default" }, scenario.location || {});
const window = {
  __HERMES_PLUGIN_SDK__: SDK,
  __HERMES_PLUGINS__: { register(name, component) { registered[name] = component; } },
  location,
  history: { state: { key: "host" }, replaceState(state, title, url) { addresses.push([state, url]); } },
  navigator: scenario.noClipboard ? {} : { clipboard: { writeText(text) { copied.push(text); return Promise.resolve(); } } },
};
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), { window, encodeURIComponent, JSON, String, Promise });
if (!window.__SIGNALBOX_VIEW__) throw new Error("index.js does not expose window.__SIGNALBOX_VIEW__");
const view = window.__SIGNALBOX_VIEW__;

function resolve(node) {
  if (node === null || node === undefined || node === false) return null;
  if (Array.isArray(node)) return node.map(resolve).filter((n) => n !== null);
  if (typeof node !== "object") return String(node);
  if (typeof node.type === "function") return resolve(node.type(Object.assign({}, node.props, { children: node.children })));
  const props = {};
  Object.keys(node.props).forEach((key) => {
    const value = node.props[key];
    props[key] = typeof value === "function" ? "[function]" : value;
  });
  const children = [];
  node.children.forEach((child) => {
    const out = resolve(child);
    if (Array.isArray(out)) out.forEach((c) => children.push(c)); else if (out !== null) children.push(out);
  });
  const out = { type: node.type, props, children };
  // the real handlers, kept off the JSON: clicks act on the tree rendered once, so each component runs once
  // and takes its state from the scenario exactly as rendered
  Object.defineProperty(out, "handlers", { value: node.props, enumerable: false });
  return out;
}

function find(node, test, out) {
  if (!node || typeof node !== "object") return out;
  if (Array.isArray(node)) { node.forEach((n) => find(n, test, out)); return out; }
  if (test(node)) out.push(node);
  node.children.forEach((child) => find(child, test, out));
  return out;
}

async function main() {
  const out = { registered: Object.keys(registered), safe: {}, hosts: {}, models: [], clicks: [], when: [], opened: [] };
  (scenario.when || []).forEach((pair) => { out.when.push(view.formatWhen(pair[0], pair[1])); });
  (scenario.urls || []).forEach((u) => { out.safe[u] = view.safeUrl(u); out.hosts[u] = view.hostOf(u); });
  (scenario.rows || []).forEach((row) => { out.models.push(view.rowModel(row, scenario.labels || {})); });
  if (typeof view.fromAddress === "function") out.address = view.fromAddress();
  // Task 7: plain functions called with JSON arguments; a throw is reported as its message
  out.results = (scenario.calls || []).map((call) => {
    try {
      return { value: JSON.parse(JSON.stringify(view[call[0]].apply(null, call[1]))) };
    } catch (error) {
      return { error: String(error && error.message || error) };
    }
  });
  const component = view[scenario.view || "Modules"];
  if (typeof component !== "function") throw new Error("no such view: " + scenario.view);
  const props = Object.assign({
    tick: 0,
    refresh() { out.refreshed = (out.refreshed || 0) + 1; },
    open(id) { out.opened.push(id); },
    back() { out.back = (out.back || 0) + 1; },
  }, scenario.props || {});
  const tree = resolve(component(props));
  out.tree = tree;
  for (const click of scenario.clicks || []) {
    const before = [fetches.length, setCalls.length, addresses.length, copied.length];
    const hits = find(tree, (n) => n.props && n.props["data-sy"] === click.target, []);
    if (!hits.length) { out.clicks.push({ target: click.target, missing: true }); continue; }
    const handler = hits[0].handlers[click.event || "onClick"];
    // click.repeat: the same handler run again at once (a double click before the page re-renders)
    for (let n = 0; n < (click.repeat || 1); n++) {
      if (typeof handler === "function") handler(click.arg === undefined ? {} : click.arg);
    }
    await new Promise((done) => setTimeout(done, 5)); // let the request's promise settle
    out.clicks.push({
      target: click.target,
      fetches: fetches.slice(before[0]),
      sets: setCalls.slice(before[1]),
      addresses: addresses.slice(before[2]),
      copied: copied.slice(before[3]),
    });
  }
  if (scenario.wait) {
    // what happens after the clicks, while answers still on their way arrive (scenario.delays)
    const before = [fetches.length, setCalls.length];
    await new Promise((done) => setTimeout(done, scenario.wait));
    out.later = { fetches: fetches.slice(before[0]), sets: setCalls.slice(before[1]) };
  }
  process.stdout.write(JSON.stringify(out));
}

main().catch((error) => { process.stderr.write(String(error && error.stack || error)); process.exit(1); });
