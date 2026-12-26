(function () {
  "use strict";
  // Signalbox dashboard tab (M9). Plain JS against the Hermes plugin SDK: no build step, no network access
  // other than this plugin's own /api/plugins/signalbox/ routes, no secret values (the API redacts).
  var SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;
  var React = SDK.React;
  var h = React.createElement;
  var useState = React.useState;
  var useEffect = React.useEffect;
  var BASE = "/api/plugins/signalbox";

  function api(path, method, body) {
    if (body === undefined) return SDK.fetchJSON(BASE + path, method ? { method: method } : undefined);
    return SDK.fetchJSON(BASE + path, { method: method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  }

  // One GET per (path, tick). The last good answer stays on screen while the next one loads, so Refresh
  // does not blank the view. `at` is when the shown answer arrived; `settled` is called when a load ends.
  function useLoad(path, tick, settled) {
    var s = useState({ loading: true, data: null, error: null, at: null, path: path });
    useEffect(function () {
      var live = true;
      s[1](function (was) {
        return { loading: true, data: was.path === path ? was.data : null, error: null, at: was.at, path: path };
      });
      function done(data, error) {
        if (!live) return;
        s[1]({ loading: false, data: data, error: error, at: Date.now(), path: path });
        if (settled) settled();
      }
      api(path).then(function (d) { done(d, null); }, function (e) { done(null, String(e && e.message || e)); });
      return function () { live = false; };
    }, [path, tick]);
    if (s[0].path && s[0].path !== path) return { loading: true, data: null, error: null, at: null };
    return s[0];
  }

  function pad(n) { return (n < 10 ? "0" : "") + n; }

  function toMillis(value) {
    if (typeof value === "number") return isFinite(value) && value > 0 ? (value < 1e11 ? value * 1000 : value) : NaN;
    if (typeof value !== "string" || !value) return NaN;
    return Date.parse(value.replace(/(\.\d{3})\d+/, "$1"));
  }

  // A stored time (ISO text, seconds or milliseconds) in this computer's time zone, with how long ago it was.
  function formatWhen(value, now) {
    var ms = toMillis(value);
    if (isNaN(ms)) return typeof value === "string" ? value : "";
    var d = new Date(ms);
    var stamp = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
    var ago = Math.floor(((now === undefined ? Date.now() : now) - ms) / 1000);
    if (ago < -60) return stamp;
    var rel = ago < 60 ? "just now" : ago < 3600 ? Math.floor(ago / 60) + " min ago" :
      ago < 172800 ? Math.floor(ago / 3600) + " h ago" : Math.floor(ago / 86400) + " d ago";
    return stamp + " (" + rel + ")";
  }

  function times(n) { return n > 1 ? n + " times" : "Once"; }

  function Status(props) {
    return h("p", { role: "status", "aria-live": "polite" }, props.text || "");
  }

  // --- Shared by the views (H6 WP3) -------------------------------------------------------------------------

  // A failed request: refused, or is its outcome unknown? Unknown means it was sent and no answer came back, so
  // it may have been applied (#242 A-6). The host's fetchJSON error carries the HTTP status: 504 from our
  // backend for a lost answer, 0 for a network failure between this page and Hermes.
  function failure(e) {
    var status = e && typeof e.status === "number" ? e.status : null;
    return { unknown: status === 504 || status === 0, text: String((e && e.message) || e) };
  }

  var GENERIC = { start: "its hooks, schedules and actions become active.",
    stop: "its hooks, schedules and actions end until it starts again." };

  // What Start or Stop changes, in the module's own words when it states them (ADR-0017).
  function lifecycleEffect(m, stopping) {
    var effects = (m && m.effects) || {};
    return stopping ? "Stopping " + m.id + ": " + (effects.stop || GENERIC.stop)
      : "Starting " + m.id + ": " + (effects.start || GENERIC.start);
  }

  // Start and Stop act only after this question. The host's dialog when it has one (focus moves into it, Esc
  // cancels); otherwise the same question in the page. Either way the effect is shown as text.
  function Confirm(props) {
    var Dialog = SDK.components && SDK.components.ConfirmDialog;
    if (Dialog) {
      return h(Dialog, { open: !!props.ask, title: props.ask ? props.ask.title : "", description: props.ask ? props.ask.text : "",
        confirmLabel: props.ask ? props.ask.label : "Confirm", cancelLabel: "Cancel", onConfirm: props.onConfirm, onCancel: props.onCancel });
    }
    if (!props.ask) return null;
    return h("div", { role: "group", "aria-label": props.ask.title, className: "sy-confirm", "data-sy": "confirm" },
      h("p", { className: "sy-confirm-text" }, h("strong", null, props.ask.title + "? "), props.ask.text),
      h("span", { className: "sy-bar" },
        h("button", { type: "button", className: "sy-button", "data-sy": "confirm-yes", onClick: props.onConfirm }, props.ask.label),
        h("button", { type: "button", className: "sy-button", "data-sy": "confirm-no", onClick: props.onCancel }, "Cancel")));
  }

  // The change path (ADR-0019), shared by the module screen and the Models area (Task 7). Each step is
  // { op, args, label, key }. Checks run in order and change nothing; applying consents to exactly those checks.
  function checkSteps(steps) {
    var items = [];
    var chain = Promise.resolve();
    steps.forEach(function (e) {
      chain = chain.then(function () {
        return api("/change/check", "POST", { op: e.op, args: e.args }).then(function (d) {
          items.push({ key: e.key, label: e.label, op: e.op, args: e.args, check: d || {} });
        });
      });
    });
    return chain.then(function () { return items; });
  }
  function verdict(c) {
    var items = (c && c.items) || [];
    var none = items.some(function (x) { return x.check.next === "none"; });
    var anyway = items.some(function (x) { return x.check.next === "apply anyway"; });
    return { none: none, anyway: anyway };
  }
  // How serious a check's answer is: the highest finding's rank (info 0 ... critical 3), -1 for nothing; what
  // the answer asks for (Apply anyway, no apply) counts too.
  var SEVERITY_RANK = { info: 0, warning: 1, high: 2, critical: 3 };
  function checkRank(c) {
    var rank = -1;
    ((c && c.findings) || []).forEach(function (f) {
      var r = SEVERITY_RANK[f && f.severity];
      if (r !== undefined && r > rank) rank = r;
    });
    if (c && c.next === "none") rank = Math.max(rank, 3);
    if (c && c.next === "apply anyway") rank = Math.max(rank, 2);
    return rank;
  }
  // Applies the checked items in order; `done` collects each applied change record. With `recheck`, every step
  // after the first is checked again just before it is applied: an ordered set (add a pool, then a model to
  // it) changes what the later steps find, and the core refuses a check whose findings have moved. A fresh
  // check is applied only when it is no more serious than what the person saw for that same step (ADR-0019:
  // consent covers what was shown). Otherwise the set stops before that step with `escalated`, `step` and the
  // fresh check (`fresh`), so the page can show it and ask for a new Apply.
  function applySteps(items, why, done, recheck) {
    var chain = Promise.resolve();
    items.forEach(function (x, i) {
      chain = chain.then(function () {
        var fresh = recheck && i > 0 ? api("/change/check", "POST", { op: x.op, args: x.args }) : Promise.resolve(x.check);
        return fresh.then(function (c) {
          c = c || {};
          if (recheck && i > 0 && checkRank(c) > checkRank(x.check)) {
            var raised = new Error("");
            raised.status = 400;
            raised.step = i;
            raised.escalated = true;
            raised.fresh = c;
            throw raised;
          }
          if (c.next === "none" || (c.next === "apply anyway" && !why)) {
            var stop = new Error((c.findings || []).filter(function (f) { return f.severity === "critical" || f.severity === "high"; })
              .map(function (f) { return String(f.message || ""); }).join(" "));
            stop.status = 400;
            stop.step = i;
            throw stop;
          }
          var body = { check_id: c.check_id };
          if (c.next === "apply anyway") { body.apply_anyway = true; body.reason = why; }
          return api("/change/apply", "POST", body).then(function (d) { done.push((d && d.change) || {}); });
        });
      });
    });
    return chain;
  }
  function undoOne(changeId) {
    return api("/change/undo/" + encodeURIComponent(changeId), "POST", {});
  }

  function Fields(props) {
    var fields = props.fields || [];
    if (!fields.length) return null;
    return h("dl", { className: "sy-fields" }, fields.map(function (f, i) {
      return h("div", { key: i }, h("dt", null, String(f.label || "")), h("dd", null, String(f.value)));
    }));
  }

  // One panel or action result as the backend prepared it: a summary, labelled fields, tables.
  function PanelView(props) {
    var v = props.view || {};
    return h("div", { className: "sy-panel", "data-sy": props.marker },
      v.summary ? h("p", { className: "sy-desc" }, String(v.summary)) : null,
      h(Fields, { fields: v.fields }),
      (v.tables || []).map(function (t, i) {
        return h(Table, { key: i, caption: String(t.title || ""), columns: (t.columns || []).map(String),
          rows: (t.rows || []).map(function (r) { return r.map(String); }) });
      }));
  }

  // A command to copy: never wrapped, selectable as a whole, with a Copy button where the clipboard works.
  function Command(props) {
    var clip = window.navigator && window.navigator.clipboard;
    return h("span", { className: "sy-cmdrow" },
      h("code", { className: "sy-cmd", "data-sy": props.marker }, props.text),
      clip && typeof clip.writeText === "function" ? h("button", { type: "button", className: "sy-button sy-copy",
        "data-sy": "copy-" + props.copyMarker, "aria-label": "Copy: " + props.text,
        onClick: function () { clip.writeText(props.text).then(function () { props.copied(props.text); }, function () {}); } }, "Copy") : null);
  }

  function Commands(props) {
    var list = props.list || [];
    if (!list.length) return null;
    return h("ul", { className: "sy-commands" }, list.map(function (c, i) {
      return h("li", { key: i }, h("span", { className: "sy-desc" }, String(c.what || "")),
        h(Command, { text: String(c.command || ""), marker: "cmd-" + props.prefix + "-" + i, copyMarker: props.prefix + "-" + i, copied: props.copied }));
    }));
  }

  // --- Modules view (H5 WP3; #206, #208, #210) ---------------------------------------------------------------
  // Every value is explained (tooltips that open on hover and on keyboard focus, a legend under the table),
  // a button that cannot succeed is disabled with the reason and the command that fixes it, and a refused
  // action shows the core's message on its row. Module-written text is always rendered as text.
  var PROG = "hermes signalbox";
  var HTTPS = /^https:\/\/([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::[0-9]{1,5})?(?:[\/?#][A-Za-z0-9._~:\/?#@!$&'()*+,;=%-]*)?$/;

  // A manifest link is third-party text: only a plain https URL is ever turned into a link.
  function safeUrl(url) {
    return typeof url === "string" && HTTPS.test(url) ? url : null;
  }

  function hostOf(url) {
    var m = typeof url === "string" ? HTTPS.exec(url) : null;
    return m ? m[1] : null;
  }

  function entry(table, key) {
    var e = table && table[key];
    return { label: (e && e.label) || String(key || ""), meaning: (e && e.meaning) || "" };
  }

  // What the Action cell of one row does, and why it may not.
  function rowModel(m, labels) {
    var active = m.status === "active";
    var missing = m.missing_grants || [];
    var caps = (labels && labels.capabilities) || {};
    var model = {
      id: m.id,
      action: active ? "deactivate" : "activate",
      actionLabel: active ? "Stop" : "Start",
      actionName: (active ? "Stop " : "Start ") + m.id,
      reason: null,
      command: null,
    };
    if (active) return model;
    if (m.mode === "disabled") {
      model.reason = "This module is disabled. Change its start mode to start it.";
    } else if (missing.length) {
      model.reason = "Can't start yet. It needs " + missing.length + (missing.length === 1 ? " permission: " : " permissions: ") +
        missing.map(function (c) { return entry(caps, c).label; }).join(", ") + ". Grant them from a terminal:";
      model.command = PROG + " module grant " + m.id + " --capability " + missing[0];
    }
    return model;
  }

  // The links of one row: the git repository, the homepage, the documentation and the upstream projects.
  function sourceLinks(m) {
    var out = [];
    function add(url, text) {
      var safe = safeUrl(url);
      if (safe) out.push({ href: safe, text: String(text) + " (" + hostOf(safe) + ")" });
    }
    var source = m.source || {};
    if (source.kind === "git" && typeof source.url === "string") add(source.url.replace(/\.git$/, ""), "Repository");
    var links = m.links || {};
    add(links.homepage, "Homepage");
    add(links.docs, "Documentation");
    (m.based_on || []).forEach(function (b) {
      if (b && b.name) add(b.url, "Based on " + b.name);
    });
    return out;
  }

  function sourceText(m) {
    var source = m.source || {};
    if (source.kind === "bundled") return "Bundled and updated with Signalbox";
    if (source.kind === "git") {
      return "Installed from git, commit " + String(source.ref || "?").slice(0, 7) + " (channel " + String(source.channel || "main") + ")";
    }
    return "Unknown";
  }

  // State answers one question: is it running? The start mode has its own column.
  function stateText(m) {
    if (m.status === "failed") return "Error";
    if (m.status === "active") return "Running";
    if ((m.missing_grants || []).length && m.mode !== "disabled") return "Needs permissions";
    return "Not running";
  }

  // Only a running module that does not report "ok" has something to say about its health.
  function healthIssue(m) {
    if (m.status !== "active" || m.health === "ok") return null;
    return m.health ? String(m.health) : "No answer";
  }

  // What differs from the ordinary case stays visible beside the name; everything else is in About.
  function tagsOf(m) {
    var out = [];
    var kind = (m.source || {}).kind;
    var update = (m.update || {}).state;
    if (kind === "git") out.push(["tag-git-" + m.id, "From git"]);
    else if (kind !== "bundled") out.push(["tag-source-" + m.id, "Unknown source"]);
    if (update === "available") out.push(["tag-update-" + m.id, "Update available"]);
    if (update === "check_failed") out.push(["tag-update-" + m.id, "Update check failed"]);
    return out;
  }

  function aboutLines(m, labels) {
    var caps = (labels && labels.capabilities) || {};
    function names(list) { return list.map(function (c) { return entry(caps, c).label; }).join(", "); }
    var granted = m.granted || [];
    var rest = (m.requested || []).filter(function (c) { return granted.indexOf(c) < 0; });
    var lines = [["Source", sourceText(m)]];
    if ((m.source || {}).kind !== "bundled") lines.push(["Update", String(m.update_text || "Unknown")]);
    lines.push(["Runs", m.isolation === "in-process" ? "inside the Signalbox process" : "in its own process"]);
    lines.push(["Permissions granted", granted.length ? names(granted) : "none"]);
    if (rest.length) lines.push(["Not granted", names(rest)]);
    if (m.license) lines.push(["License", String(m.license)]);
    return lines;
  }

  // One control beside the module's name: where it comes from, how it updates, what it may do, its links.
  // It opens on hover, on keyboard focus and on click or tap; Esc closes it (WCAG 2.2, 1.4.13).
  function About(props) {
    var m = props.m;
    var mode = useState("auto"); // "auto": hover and focus decide; "open": pinned by a click; "off": closed by Esc
    var id = "sy-about-" + m.id;
    function rest() { if (mode[0] === "off") mode[1]("auto"); }
    return h("span", { className: "sy-about", "data-sy": "about-wrap-" + m.id, onBlur: rest, onMouseLeave: rest,
      onKeyDown: function (e) { if (e && e.key === "Escape") mode[1]("off"); } },
      h("button", { type: "button", className: "sy-about-button", "data-sy": "about-" + m.id, "aria-label": "About " + m.id,
        "aria-expanded": mode[0] === "open" ? "true" : "false", "aria-controls": id,
        onClick: function () { mode[1](mode[0] === "open" ? "off" : "open"); } }, "\u24D8"),
      h("span", { id: id, className: "sy-about-panel" + (mode[0] === "auto" ? "" : " sy-about-" + mode[0]), "data-sy": "about-panel-" + m.id },
        aboutLines(m, props.labels).map(function (line) {
          return h("span", { key: line[0], className: "sy-about-line" }, h("strong", null, line[0] + ": "), line[1]);
        }),
        sourceLinks(m).map(function (l, i) {
          return h("a", { key: i, className: "sy-link", href: l.href, rel: "noopener noreferrer", target: "_blank" }, l.text);
        })));
  }

  // A term with its meaning: shown on hover and on keyboard focus, closed with Esc (WCAG 2.2, 1.4.13).
  function Term(props) {
    var off = useState(false);
    var tip = "sy-tip-" + props.marker;
    return h("span", { className: "sy-term", tabIndex: 0, "aria-describedby": tip, "data-sy": props.marker,
      onKeyDown: function (e) { if (e && e.key === "Escape") off[1](true); },
      onBlur: function () { off[1](false); } },
      props.text,
      h("span", { role: "tooltip", id: tip, className: off[0] ? "sy-tip sy-tip-off" : "sy-tip" }, props.meaning));
  }

  function Legend(props) {
    var groups = [["Status", props.labels.statuses], ["Start mode", props.labels.modes]];
    return h("details", { className: "sy-legend", "data-sy": "legend" },
      h("summary", null, "What the columns mean"),
      groups.map(function (g) {
        return h("dl", { key: g[0] }, h("dt", { className: "sy-legend-group" }, g[0]),
          Object.keys(g[1] || {}).map(function (k) {
            return h("dd", { key: k }, h("strong", null, g[1][k].label), ": " + g[1][k].meaning);
          }));
      }),
      h("dl", null, h("dt", { className: "sy-legend-group" }, "Health"),
        h("dd", null, "A running module whose own check reports a problem shows it under its state.")),
      h("dl", null, h("dt", { className: "sy-legend-group" }, "About (\u24D8)"),
        h("dd", null, "Beside each name: where the module comes from, how it updates, its permissions, licence and links. " +
          "Point at it, move to it with Tab, or click it; Esc closes it.")),
      h("dl", null, h("dt", { className: "sy-legend-group" }, "Action"),
        h("dd", null, "Start or stop a module. Permissions are granted from a terminal or a Hermes chat, never here.")));
  }

  function Modules(props) {
    var st = useLoad("/modules", props.tick, props.settled);
    var lb = useLoad("/labels", 0);
    var errors = useState({});
    var pending = useState(null); // H6 WP3: a Start, Stop or Disable waiting for the operator's yes
    if (st.loading && !st.data) return h(Status, { text: "Loading modules" });
    if (st.error) return h(Status, { text: "Could not load modules: " + st.error });
    var labels = lb.data || {};

    function run(m, path, body) {
      api("/modules/" + encodeURIComponent(m.id) + path, "POST", body).then(function () {
        var next = Object.assign({}, errors[0]);
        delete next[m.id];
        errors[1](next);
        props.refresh();
      }, function (e) {
        // never discard a refusal: the core's message stays on the row until the next action. An unknown
        // outcome is kept apart: it may have been applied (#242 A-6).
        var f = failure(e);
        var next = Object.assign({}, errors[0]);
        next[m.id] = f.unknown ? { unknown: f.text } : f.text;
        errors[1](next);
      });
    }

    function ask(m, model) {
      var stopping = model.action === "deactivate";
      pending[1]({ id: m.id, path: "/" + model.action, title: model.actionName, label: model.actionLabel,
        text: lifecycleEffect(m, stopping) });
    }

    function setMode(m, mode) {
      if (mode === "disabled" && m.status === "active") { // disabling a running module stops it: ask first
        pending[1]({ id: m.id, path: "/mode", body: { mode: mode }, title: "Disable " + m.id, label: "Disable and stop",
          text: lifecycleEffect(m, true) });
        return;
      }
      run(m, "/mode", { mode: mode });
    }

    var keys = Object.keys(errors[0]);
    var unknown = keys.filter(function (k) { return typeof errors[0][k] === "object"; }).length;
    var failed = keys.length - unknown;
    var live = (failed ? failed + (failed === 1 ? " action was refused. See its row." : " actions were refused. See their rows.") : "") +
      (failed && unknown ? " " : "") +
      (unknown ? unknown + (unknown === 1 ? " action has an unknown outcome. See its row." : " actions have an unknown outcome. See their rows.") : "");
    var rows = st.data || [];
    function count(test) { return rows.filter(test).length; }
    var summary = count(function (m) { return m.status === "active"; }) + " of " + rows.length + " modules running \u00B7 " +
      count(function (m) { return m.status === "failed"; }) + " failed \u00B7 " +
      count(function (m) { return stateText(m) === "Needs permissions"; }) + " waiting for permissions";
    return h("section", { "aria-labelledby": "sy-modules-h" },
      h("h2", { id: "sy-modules-h" }, "Modules"),
      h("p", { className: "sy-help" }, "What is installed, whether it is running, and what each module needs before it can start."),
      h("p", { className: "sy-summary", "data-sy": "summary" }, summary),
      h("p", { role: "status", "aria-live": "polite", "data-sy": "live", className: "sy-live" }, live),
      h("table", { className: "sy-table" },
        h("caption", { className: "sy-caption" }, "Installed modules"),
        h("thead", null, h("tr", null,
          ["Module", "State", "Start mode", "Version", "Action"].map(function (c) {
            return h("th", { scope: "col", key: c }, c);
          }))),
        h("tbody", null, rows.map(function (m) {
          var model = rowModel(m, labels);
          var status = entry(labels.statuses, m.status);
          var reasonId = "sy-reason-" + m.id;
          var error = errors[0][m.id];
          var issue = healthIssue(m);
          return h("tr", { key: m.id, "data-sy": "row-" + m.id },
            h("th", { scope: "row" },
              h("span", { className: "sy-namerow" }, h("span", { className: "sy-name" }, m.id), h(About, { m: m, labels: labels }),
                tagsOf(m).map(function (t) { return h("span", { key: t[0], className: "sy-badge sy-tag", "data-sy": t[0] }, t[1]); }),
                h("button", { type: "button", className: "sy-button sy-open", "data-sy": "open-" + m.id, "aria-label": "Details for " + m.id,
                  onClick: function () { if (props.open) props.open(m.id); } }, "Details")),
              m.summary ? h("span", { className: "sy-desc" }, String(m.summary)) : null),
            h("td", null, h(Term, { marker: "state-" + m.id, text: stateText(m), meaning: status.meaning }),
              issue ? h("span", { className: "sy-desc", "data-sy": "health-" + m.id }, "Health: " + issue) : null,
              m.status === "failed" && m.error ? h("span", { className: "sy-desc" }, String(m.error)) : null),
            h("td", { className: "sy-nowrap" }, h("select", { "data-sy": "mode-" + m.id, "aria-label": "Start mode for " + m.id, value: m.mode || "manual",
              onChange: function (e) { setMode(m, e.target.value); } },
              ["auto", "manual", "disabled"].map(function (k) {
                var mode = entry(labels.modes, k);
                return h("option", { key: k, value: k, title: mode.meaning }, mode.label);
              }))),
            h("td", { className: "sy-nowrap" }, String(m.version || "")),
            h("td", null,
              h("button", { type: "button", "data-sy": "action-" + m.id, className: "sy-button", "aria-label": model.actionName,
                "aria-disabled": model.reason ? "true" : "false", "aria-describedby": model.reason ? reasonId : null,
                onClick: function () { if (!model.reason) ask(m, model); } }, model.actionLabel),
              model.reason ? h("span", { id: reasonId, className: "sy-reason", "data-sy": "reason-" + m.id }, model.reason,
                model.command ? h("code", null, " " + model.command) : null) : null,
              error && typeof error === "object" ? h("p", { role: "alert", className: "sy-error", "data-sy": "unknown-" + m.id },
                "Outcome unknown: " + String(error.unknown).replace(/^Outcome unknown: /, "") + " Refresh to see whether it was applied.") :
                error ? h("p", { role: "alert", className: "sy-error", "data-sy": "error-" + m.id }, "Refused: " + error) : null));
        }))),
      h(Confirm, { ask: pending[0], onCancel: function () { pending[1](null); }, onConfirm: function () {
        var p = pending[0];
        pending[1](null);
        if (p) run({ id: p.id }, p.path, p.body);
      } }),
      h(Legend, { labels: labels }));
  }

  // --- Inbox view (H5 WP4; #208) -------------------------------------------------------------------------
  // Notices as the backend grouped them: when, how serious (icon, word and meaning, never colour alone),
  // labelled detail fields, repeats counted. A failed acknowledge is shown, not swallowed.
  var FILTERS = [["open", "Open"], ["acked", "Acknowledged"], ["all", "All"]];
  var EMPTY = { open: "Nothing needs your attention.", acked: "No acknowledged notices.", all: "No notices yet." };
  var ICONS = { critical: "\u25A0", high: "\u25B2", medium: "\u25C6", low: "\u25CB", info: "\u25CF" };

  function Inbox(props) {
    var filter = useState("open");
    var st = useLoad("/inbox?state=" + filter[0], props.tick, props.settled);
    var error = useState("");
    var groups = (st.data && st.data.groups) || [];

    // Acknowledge every notice in a group. What worked is shown by reloading; what did not is said.
    function send(paths) {
      var ok = 0, failed = "", left = paths.length;
      function end() {
        left -= 1;
        if (left) return;
        error[1](failed);
        if (ok) props.refresh();
      }
      paths.forEach(function (path) {
        api(path, "POST").then(function () { ok += 1; end(); },
          function (e) { failed = String((e && e.message) || e); end(); });
      });
    }

    return h("section", { "aria-labelledby": "sy-inbox-h" },
      h("h2", { id: "sy-inbox-h" }, "Inbox"),
      h("p", { className: "sy-help", "data-sy": "inbox-note" },
        "Notices from Signalbox and its modules that need a person: a module failed, a limit was reached, something was refused. " +
        "They are kept on this computer; nothing leaves this machine. They are written for you: the model cannot list or acknowledge them."),
      h("div", { role: "group", "aria-label": "Which notices to show", className: "sy-bar" },
        FILTERS.map(function (f) {
          return h("button", { type: "button", key: f[0], className: "sy-button", "data-sy": "filter-" + f[0],
            "aria-pressed": filter[0] === f[0] ? "true" : "false", onClick: function () { filter[1](f[0]); } }, f[1]);
        }),
        filter[0] === "open" && groups.length ? h("button", { type: "button", className: "sy-button", "data-sy": "ack-all",
          onClick: function () { send(["/inbox/ack_all"]); } }, "Acknowledge all") : null),
      error[0] ? h("p", { role: "alert", className: "sy-error", "data-sy": "inbox-error" }, "Could not acknowledge: " + error[0]) : null,
      st.loading && !st.data ? h(Status, { text: "Loading inbox" }) :
        st.error ? h(Status, { text: "Inbox unavailable: " + st.error }) :
          !groups.length ? h("p", { className: "sy-empty" }, EMPTY[filter[0]]) :
            h("ul", { className: "sy-notices" }, groups.map(function (g) {
              var id = g.ids[0];
              return h("li", { key: id, className: "sy-notice", "data-sy": "notice-" + id },
                h("span", { className: "sy-badge sy-sev-" + g.severity },
                  h("span", { "aria-hidden": "true" }, (ICONS[g.severity] || ICONS.info) + " "),
                  h(Term, { marker: "sev-" + id, text: String(g.severity_label || g.severity), meaning: String(g.severity_meaning || "") })),
                h("strong", { className: "sy-notice-title" }, " " + String(g.title || "")),
                h("span", { className: "sy-desc" }, "From " + String(g.module || "Signalbox") + " \u00B7 " + formatWhen(g.at) +
                  (g.count > 1 ? " \u00B7 " + times(g.count) : "") + (g.state === "acked" ? " \u00B7 Acknowledged" : "")),
                g.text ? h("p", { className: "sy-notice-text" }, String(g.text)) : null,
                g.fields && g.fields.length ? h("dl", { className: "sy-fields" }, g.fields.map(function (f, i) {
                  return h("div", { key: i }, h("dt", null, String(f.label)), h("dd", null, String(f.value)));
                })) : null,
                g.state === "open" ? h("button", { type: "button", className: "sy-button", "data-sy": "ack-" + id,
                  "aria-label": "Acknowledge: " + String(g.title || ""),
                  onClick: function () {
                    send(g.ids.map(function (one) { return "/inbox/" + encodeURIComponent(one) + "/ack"; }));
                  } }, g.count > 1 ? "Acknowledge all " + g.count : "Acknowledge") : null);
            })));
  }

  // --- Reports view (H5 WP4; #207) -----------------------------------------------------------------------
  // The answer first (one-line summary), then what the report is for, then a readable table. The stored
  // report is still there, collapsed, for anyone who wants the JSON.
  var KINDS = [["health", "Health"], ["usage", "Usage"], ["security", "Security"], ["changes", "Changes"]];

  function Table(props) {
    return h("table", { className: "sy-table" },
      h("caption", { className: "sy-caption" }, props.caption),
      h("thead", null, h("tr", null, props.columns.map(function (c) { return h("th", { scope: "col", key: c }, c); }))),
      h("tbody", null, props.rows.map(function (cells, i) {
        return h("tr", { key: i }, cells.map(function (cell, j) {
          return j ? h("td", { key: j }, cell) : h("th", { scope: "row", key: j }, cell);
        }));
      })));
  }

  function reportBody(kind, view) {
    var rows = view.rows || [];
    if (kind === "health") {
      if (!rows.length) return h("p", { className: "sy-empty" }, "No modules are installed.");
      return h(Table, { caption: "Module health", columns: ["Module", "State", "Details", "Needs"],
        rows: rows.map(function (r) { return [String(r.id), String(r.state), String(r.detail || ""), (r.needs || []).join(", ") || "Nothing"]; }) });
    }
    if (kind === "security") {
      if (!rows.length) return h("p", { className: "sy-empty" }, "Nothing was refused in the recent records.");
      return h(Table, { caption: "Recent refusals, newest first", columns: ["When", "Module", "What happened", "Permission", "Refused by", "How often"],
        rows: rows.map(function (r) {
          return [formatWhen(r.when), String(r.module || ""), String(r.what), String(r.permission || ""), String(r.who), times(r.count)];
        }) });
    }
    if (kind === "changes") {
      if (!rows.length) return h("p", { className: "sy-empty" }, "No changes in the recent records.");
      return h(Table, { caption: "Recent changes, newest first", columns: ["When", "What changed", "How often"],
        rows: rows.map(function (r) { return [formatWhen(r.when), String(r.what), times(r.count)]; }) });
    }
    var sections = view.sections || [];
    if (!sections.length) return h("p", { className: "sy-empty" }, "No module is reporting usage yet. Start the meter or router module to see it here.");
    return sections.map(function (sec) {
      return h("section", { key: sec.name, className: "sy-usage" }, h("h3", null, String(sec.name)),
        h("ul", null, (sec.lines || []).map(function (line, i) { return h("li", { key: i }, String(line)); })));
    });
  }

  function ReportBody(props) {
    var report = props.report && typeof props.report === "object" ? props.report : {};
    var summary = report.summary || {};
    var view = report.view || {};
    var raw = {};
    Object.keys(report).forEach(function (k) { if (k !== "view") raw[k] = report[k]; });
    var lines = props.kind === "health" || props.kind === "usage" ? (summary.lines || []) : [];
    return h("div", { className: "sy-report" },
      h("p", { className: "sy-headline", "data-sy": "headline", role: view.audit_ok === false ? "alert" : null }, String(summary.headline || "")),
      h("p", { className: "sy-help", "data-sy": "purpose" }, String(report.purpose || "")),
      lines.length ? h("ul", { "data-sy": "attention", "aria-label": "What needs attention" },
        lines.map(function (line, i) { return h("li", { key: i }, String(line)); })) : null,
      reportBody(props.kind, view),
      h("details", { className: "sy-raw", "data-sy": "raw" }, h("summary", null, "Raw data (JSON)"),
        h("pre", { className: "sy-pre", tabIndex: 0 }, JSON.stringify(raw, null, 2))));
  }

  function Report(props) {
    var kind = useState("health");
    var st = useLoad("/report/" + kind[0], props.tick, props.settled);
    return h("section", { "aria-labelledby": "sy-report-h" },
      h("h2", { id: "sy-report-h" }, "Reports"),
      h("p", { className: "sy-help" }, "Read-only summaries of what Signalbox has recorded on this computer. Choosing one changes nothing."),
      h("label", null, "Report ",
        h("select", { "data-sy": "report-kind", value: kind[0], onChange: function (e) { kind[1](e.target.value); } },
          KINDS.map(function (k) { return h("option", { key: k[0], value: k[0] }, k[1]); }))),
      st.loading && !st.data ? h(Status, { text: "Loading report" }) :
        st.error ? h(Status, { text: "Report unavailable: " + st.error }) :
          h(ReportBody, { report: st.data, kind: kind[0] }));
  }

  // --- Module screen and core screen (H6 WP3; ADR-0016) ----------------------------------------------------
  // One module, or Signalbox itself, in five sections: configuration, controls, status, results, log and
  // report. The backend prepares every sentence (GET /screen/{id}, GET /core); this lays it out. Grants,
  // installs, updates and settings are commands to copy; buttons run only what changes nothing.
  function settingsTable(x) {
    if (x.empty) return h("p", { className: "sy-empty" }, String(x.empty));
    return h(Table, { caption: "Settings", columns: ["Setting", "Value", "Default", "From", "What it means"],
      rows: (x.rows || []).map(function (r) {
        var meaning = String(r.meaning || "") + (r.range ? " Range: " + r.range + "." : "") + (r.choices ? " Choices: " + r.choices + "." : "");
        return [String(r.key), String(r.value), String(r.default), String(r.source), meaning];
      }) });
  }

  function ModuleScreen(props) {
    var id = props.id;
    var st = useLoad("/screen/" + encodeURIComponent(id), props.tick, props.settled);
    var pending = useState(null); // a Start or Stop waiting for the operator's yes
    var life = useState(null);    // the last Start or Stop that failed: { unknown, text }
    var results = useState({});   // action name -> { view } or { error }
    var copied = useState("");    // the command last put on the clipboard
    var picked = useState(null);  // H6 WP5: the Results section for a period the operator chose
    // H6 WP10a (ADR-0019): the change form. Edits only collect pending changes; Check sends each to the core's
    // change check and shows what it found; Apply consents to exactly those checks.
    var edits = useState({});     // key -> { op, args, label }: the pending changes
    var checked = useState(null); // { items: [{ key, label, check }] } or { error }
    var reason = useState("");    // why a high finding is applied anyway
    var applied = useState(null); // { changes: [public change], error }
    var recap = useState(null);   // the recap from Finish and review, or { error }
    var guided = useState(false); // Guided adds an explanation under each step; it never blocks
    var drafts = useState({});    // action name -> { arg: value } typed into a change action's form
    var back = h("button", { type: "button", className: "sy-button", "data-sy": "back", onClick: props.back }, "\u2190 All modules");
    if (st.loading && !st.data) return h("section", { className: "sy-screen" }, back, h(Status, { text: "Loading " + id }));
    if (st.error) return h("section", { className: "sy-screen" }, back, h(Status, { text: "Could not load " + id + ": " + st.error }));
    var s = st.data || {};
    var sections = s.sections || [];
    var base = "/modules/" + encodeURIComponent(id);

    function lifecycle(p) {
      api(base + p.path, "POST").then(function () { life[1](null); props.refresh(); },
        function (e) { life[1](failure(e)); });
    }
    function pickPeriod(key) {
      // H6 WP5: only the Results section is fetched again; the rest of the screen stays as it is
      picked[1]({ key: key, loading: true });
      api("/screen/" + encodeURIComponent(id) + "/results?period=" + encodeURIComponent(key)).then(function (d) {
        picked[1]({ key: key, section: d || {} });
      }, function (e) {
        picked[1]({ key: key, error: failure(e).text });
      });
    }

    function resultsBody(x) {
      var p = picked[0];
      var rs = p && p.section ? p.section : x;
      var current = p ? p.key : null;
      var periods = (x.periods || []).length && x.available !== false ? h("div", { key: "p", className: "sy-cmdrow", role: "group",
        "aria-label": "Period", "data-sy": "results-periods" }, x.periods.map(function (q) {
          var on = current ? q.key === current : !!q.current;
          return h("button", { type: "button", key: q.key, className: "sy-button", "aria-pressed": on ? "true" : "false",
            "data-sy": "results-period-" + q.key, onClick: function () { if (!on) pickPeriod(q.key); } }, String(q.label));
        })) : null;
      var standard = rs.standard ? h("p", { key: "st", className: "sy-help", "data-sy": "results-standard" }, "Standard: " + String(rs.standard)) : null;
      if (p && p.loading) return [periods, h(Status, { key: "l", text: "Loading results" })];
      if (p && p.error) return [periods, h("p", { key: "e", role: "alert", className: "sy-error" }, "Could not read the results: " + p.error)];
      if (rs.available === false) return [standard, h("p", { key: "t", className: "sy-empty", "data-sy": "results-text" }, String(rs.text || ""))];
      return [
        h("p", { key: "s", className: "sy-desc", "data-sy": "results-summary" }, String(rs.summary || "")),
        standard,
        periods,
        h(Fields, { key: "f", fields: rs.fields }),
        (rs.tables || []).map(function (t, i) {
          var rows = (t.rows || []).map(function (r) { return r.map(String); });
          return rows.length ? h("div", { key: "t" + i, "data-sy": "results-table-" + i }, h(Table, { caption: String(t.title || ""), columns: (t.columns || []).map(String), rows: rows })) :
            h("p", { key: "t" + i, className: "sy-empty" }, String(t.title || "") + ": none.");
        }),
        rs.note ? h("p", { key: "n", className: "sy-help", "data-sy": "results-note" }, String(rs.note)) : null,
        rs.command ? h(Commands, { key: "c", list: [{ what: "The same in a terminal", command: rs.command }], prefix: "results", copied: copied[1] }) : null];
    }

    // --- H6 WP10a: the change form ------------------------------------------------------------------------
    function setEdits(next) { edits[1](next); checked[1](null); } // an edit after a check needs a new check
    function putEdit(key, change, drop) {
      var next = Object.assign({}, edits[0]);
      (drop || []).forEach(function (k) { delete next[k]; });
      if (change) next[key] = change; else delete next[key];
      setEdits(next);
    }
    function runChecks() {
      var keys = Object.keys(edits[0]);
      if (!keys.length) return;
      checkSteps(keys.map(function (k) {
        var e = edits[0][k];
        return { key: k, label: e.label, op: e.op, args: e.args };
      })).then(function (items) { checked[1]({ items: items }); reason[1](""); },
        function (e) { checked[1]({ error: failure(e).text }); });
    }
    function applyChecks() {
      var c = checked[0];
      if (!c || !c.items) return;
      var v = verdict(c);
      var why = String(reason[0] || "").trim();
      if (v.none || (v.anyway && why.length < 5)) return;
      var done = [];
      applySteps(c.items, why, done, false).then(function () {
        applied[1]({ changes: done }); edits[1]({}); checked[1](null); reason[1](""); props.refresh();
      }, function (e) {
        applied[1]({ changes: done, error: failure(e).text }); checked[1](null); props.refresh();
      });
    }
    function undoChange(changeId) {
      undoOne(changeId).then(function () {
        var was = applied[0] || { changes: [] };
        applied[1]({ changes: (was.changes || []).map(function (c) {
          return c.id === changeId ? Object.assign({}, c, { undone: true, can_undo: false }) : c;
        }) });
        props.refresh();
      }, function (e) { applied[1](Object.assign({}, applied[0], { error: failure(e).text })); });
    }
    function finishSession() {
      api("/change/finish", "POST").then(function (d) { recap[1](d || {}); },
        function (e) { recap[1]({ error: failure(e).text }); });
    }
    function undoSession(sessionId) {
      api("/change/undo_session/" + encodeURIComponent(sessionId), "POST", {}).then(function () {
        recap[1](null); applied[1](null); props.refresh();
      }, function (e) { recap[1](Object.assign({}, recap[0], { error: failure(e).text })); });
    }

    var SEVERITY = { info: "Note", warning: "Warning", high: "High", critical: "Critical" };
    function guide(key, text) {
      return guided[0] ? h("p", { key: "g-" + key, className: "sy-help", "data-sy": "guide-" + key }, text) : null;
    }
    function settingField(r) {
      var e = r.edit;
      var pend = edits[0]["config:" + r.key];
      var value = pend && pend.args && pend.args.value !== undefined ? String(pend.args.value) : String(e.value);
      function changed(ev) {
        var v = String(ev && ev.target ? ev.target.value : "");
        if (v === String(e.value)) putEdit("config:" + r.key, null);
        else putEdit("config:" + r.key, { op: "config set", args: { module: id, key: r.key, value: v },
          label: "Set " + r.key + " from " + r.value + " to " + v });
      }
      var common = { "data-sy": "set-" + r.key, "aria-label": r.key, value: value, onChange: changed };
      if (e.kind === "boolean" || e.kind === "choice") {
        var options = e.kind === "boolean" ? ["true", "false"] : (e.choices || []);
        return h("select", common, options.map(function (o) { return h("option", { key: o, value: o }, String(o)); }));
      }
      if (e.kind === "number") {
        return h("input", Object.assign({ type: "number", min: e.minimum, max: e.maximum, size: 6 }, common));
      }
      return h("input", Object.assign({ type: "text", size: 30, placeholder: e.kind === "list" ? "a, b, c" : "" }, common));
    }
    function changeForm(x) {
      var rows = (x.rows || []).filter(function (r) { return r && r.key; });
      var perms = x.permissions || [];
      var mode = x.mode || {};
      var pendingMode = edits[0].mode;
      var keys = Object.keys(edits[0]);
      var c = checked[0];
      var v = verdict(c);
      var why = String(reason[0] || "");
      var rc = recap[0];
      return h("div", { key: "form", className: "sy-change-form", "data-sy": "change-form" },
        h("h4", null, "Change"),
        h("div", { className: "sy-bar", role: "group", "aria-label": "How the form explains itself" },
          h("button", { type: "button", className: "sy-button", "aria-pressed": guided[0] ? "false" : "true",
            "data-sy": "mode-direct", onClick: function () { guided[1](false); } }, "Direct"),
          h("button", { type: "button", className: "sy-button", "aria-pressed": guided[0] ? "true" : "false",
            "data-sy": "mode-guided", onClick: function () { guided[1](true); } }, "Guided"),
          h("span", { className: "sy-desc" }, "Guided adds an explanation under each step; it never blocks.")),
        rows.length ? h("div", { "data-sy": "edit-settings" },
          guide("settings", "Each value is checked against what " + id + " declares before anything changes. A running module restarts to use a new value; Undo puts the old one back."),
          h("table", { className: "sy-table" },
            h("thead", null, h("tr", null, ["Setting", "New value", ""].map(function (t) { return h("th", { key: t, scope: "col" }, t); }))),
            h("tbody", null, rows.map(function (r) {
              return h("tr", { key: r.key },
                h("td", null, String(r.key), guided[0] ? h("span", { className: "sy-desc" }, String(r.meaning || "")) : null),
                h("td", null, r.edit ? settingField(r) :
                  h("span", { className: "sy-reason", "data-sy": "set-reason-" + r.key }, String(r.edit_reason || ""))),
                h("td", null, r.edit && r.source === "config.toml" ? h("button", { type: "button", className: "sy-button",
                  "data-sy": "reset-" + r.key, onClick: function () {
                    putEdit("config:" + r.key, { op: "config set", args: { module: id, key: r.key, reset: true },
                      label: "Reset " + r.key + " to its default (" + r.default + ")" });
                  } }, "Use default") : null));
            })))) : null,
        perms.length ? h("fieldset", { "data-sy": "edit-permissions" },
          h("legend", null, "Permissions"),
          guide("permissions", "A permission lets " + id + " do one kind of thing. Only what its manifest requests can be granted; a wide one is a warning and raises an Inbox notice."),
          perms.map(function (p) {
            var cap = p.capability;
            var pend = edits[0]["grant:" + cap] ? true : edits[0]["revoke:" + cap] ? false : null;
            return h("label", { key: cap, className: "sy-check" },
              h("input", { type: "checkbox", "data-sy": "perm-" + cap, checked: pend === null ? !!p.granted : pend,
                onChange: function (ev) {
                  var want = !!(ev && ev.target && ev.target.checked);
                  if (want === !!p.granted) { putEdit("grant:" + cap, null, ["revoke:" + cap]); return; }
                  putEdit((want ? "grant:" : "revoke:") + cap, { op: want ? "module grant" : "module revoke",
                    args: { id: id, capability: cap }, label: (want ? "Grant " : "Revoke ") + p.label + " (" + cap + ")" },
                    [(want ? "revoke:" : "grant:") + cap]);
                } }), " ", String(p.label), " ", h("code", null, String(cap)));
          })) : null,
        (mode.choices || []).length ? h("label", { className: "sy-bar" }, "Start mode ",
          h("select", { "data-sy": "edit-mode", value: pendingMode ? pendingMode.args.mode : String(mode.value || ""),
            onChange: function (ev) {
              var m = String(ev && ev.target ? ev.target.value : "");
              var choice = (mode.choices || []).filter(function (o) { return o.key === m; })[0];
              if (m === mode.value) putEdit("mode", null);
              else putEdit("mode", { op: "module mode", args: { id: id, mode: m }, label: "Start mode: " + (choice ? choice.label : m) });
            } }, (mode.choices || []).map(function (o) { return h("option", { key: o.key, value: o.key }, String(o.label)); })),
          guide("mode", "Auto starts the module when Signalbox starts; Manual only when you start it; Disabled never.")) : null,
        x.registry ? registryForm(x.registry) : null,
        h("div", { className: "sy-pending", "data-sy": "pending" },
          h("h4", null, "Pending changes"),
          keys.length ? h("ul", null, keys.map(function (k) {
            return h("li", { key: k }, String(edits[0][k].label), " ",
              h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "drop-" + k,
                onClick: function () { putEdit(k, null); } }, "Remove"));
          })) : h("p", { className: "sy-empty" }, "No pending changes."),
          h("p", { className: "sy-help" }, "Nothing changes until the check has run and you press Apply."),
          guide("pending", "Check shows what each change would do and anything risky. Warnings apply and raise an Inbox notice; a high finding needs Apply anyway with a reason; a critical one cannot be applied."),
          h("div", { className: "sy-bar" },
            h("button", { type: "button", className: "sy-button", "data-sy": "check", "aria-disabled": keys.length ? "false" : "true",
              onClick: runChecks }, "Check"),
            h("button", { type: "button", className: "sy-button", "data-sy": "discard", onClick: function () { setEdits({}); } }, "Discard"),
            h("button", { type: "button", className: "sy-button", "data-sy": "finish", onClick: finishSession }, "Finish and review"))),
        c ? h("div", { className: "sy-checks", "data-sy": "checks" },
          c.error ? h("p", { role: "alert", className: "sy-error" }, "Refused: " + c.error) : [
            h("ul", { key: "i" }, (c.items || []).map(function (it) {
              var found = it.check.findings || [];
              return h("li", { key: it.key }, h("strong", null, String(it.check.summary || it.label)),
                found.length ? h("ul", null, found.map(function (f, i) {
                  return h("li", { key: i, className: "sy-sev-" + f.severity },
                    (SEVERITY[f.severity] || "Note") + ": " + String(f.message || "") + (f.fix ? " " + String(f.fix) : ""));
                })) : h("span", { className: "sy-desc" }, "Nothing to note."));
            })),
            v.none ? h("p", { key: "n", role: "alert", className: "sy-error" }, "A critical finding: this cannot be applied. Remove that change, or fix what the check names.") :
              h("div", { key: "a", className: "sy-bar" },
                v.anyway ? h("label", null, "Reason for applying anyway (kept in the audit log and the recap) ",
                  h("input", { type: "text", size: 40, "data-sy": "reason", value: why,
                    onChange: function (ev) { reason[1](String(ev && ev.target ? ev.target.value : "")); } })) : null,
                h("button", { type: "button", className: "sy-button", "data-sy": "apply",
                  "aria-disabled": v.anyway && why.trim().length < 5 ? "true" : "false", onClick: applyChecks },
                  v.anyway ? "Apply anyway" : "Apply"))]) : null,
        applied[0] ? h("div", { className: "sy-applied", "data-sy": "applied" },
          h("h4", null, "Applied"),
          h("ul", null, (applied[0].changes || []).map(function (ch) {
            return h("li", { key: ch.id }, String(ch.summary || ""), ch.undone ? " (undone)" : "",
              ch.can_undo ? h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "undo-" + ch.id,
                onClick: function () { undoChange(ch.id); } }, "Undo") : null);
          })),
          applied[0].error ? h("p", { role: "alert", className: "sy-error" }, "Refused: " + applied[0].error) : null) : null,
        rc ? h("div", { className: "sy-recap", "data-sy": "recap" },
          rc.error ? h("p", { role: "alert", className: "sy-error" }, "Refused: " + rc.error) : [
            h("h4", { key: "t" }, String((rc.view && rc.view.title) || "Configuration session " + (rc.session || ""))),
            h("ul", { key: "c" }, (rc.changes || []).map(function (ch, i) {
              return h("li", { key: ch.id || i }, formatWhen(ch.at) + ", " + String(ch.actor || "") + ": " + String(ch.summary || ch.op || "") + (ch.undone ? " (undone)" : ""));
            })),
            [["widened", "Wider than before"], ["narrowed", "Narrower than before"], ["running", "Modules started or stopped"], ["routing", "Routing"]].map(function (g) {
              var lines = ((rc.security || {})[g[0]]) || [];
              return lines.length ? h("div", { key: g[0] }, h("strong", null, g[1]), h("ul", null, lines.map(function (l, i) { return h("li", { key: i }, String(l)); }))) : null;
            }),
            (rc.applied_anyway || []).map(function (a, i) {
              return h("p", { key: "aa" + i }, "Applied anyway: " + String(a.summary || "") + " Reason: " + String(a.reason || ""));
            }),
            rc.undo && rc.undo.session && rc.session ? h("button", { key: "u", type: "button", className: "sy-button", "data-sy": "undo-session",
              onClick: function () { undoSession(rc.session); } }, "Undo the whole session") : null]) : null);
    }

    // --- H6 WP10b: the resources registry (the approved mockup) ---------------------------------------------
    // Each control adds a pending change to the form above; Check and Apply work as for any change.
    function resChange(key, action, args, label) {
      putEdit(key, { op: "module action", args: { id: "resources", action: action, args: args }, label: label });
    }
    function routerChange(key, action, args, label) {
      putEdit(key, { op: "module action", args: { id: "router", action: action, args: args }, label: label });
    }
    function value(ev) { return String(ev && ev.target ? ev.target.value : ""); }
    function registryForm(reg) {
      if (reg.error) return h("div", { "data-sy": "registry" }, h("p", { role: "alert", className: "sy-error" }, "Could not read the registry: " + reg.error));
      var cat = reg.catalog || {};
      var paid = reg.paid || {};
      var newPool = drafts[0]["#pool"] || {};
      var pendState = function (m) { var e = edits[0]["res:state:" + m.id]; return e ? e.args.args.state : m.state; };
      return h("div", { className: "sy-registry", "data-sy": "registry" },
        h("h4", null, "1. Catalog"),
        guide("catalog", "Models come from the models.dev list Hermes keeps on this computer. Importing adds them switched off; nothing is routed until you switch a model on and put it in a pool."),
        h("p", null, String(cat.text || ""), " ",
          h("button", { type: "button", className: "sy-button", "data-sy": "import-again", onClick: function () {
            resChange("res:import_preview", "import_preview", {}, "Stage an import from the models.dev file");
          } }, "Import again\u2026")),
        (cat.pending || []).map(function (p) {
          return h("p", { key: p.id, className: "sy-desc" }, "Staged import " + p.id + " (" + p.source + "): ",
            h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "importapply-" + p.id, onClick: function () {
              resChange("res:import:" + p.id, "import_apply", { import_id: p.id }, "Apply staged import " + p.id);
            } }, "Apply"), " ",
            h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "importdiscard-" + p.id, onClick: function () {
              resChange("res:import:" + p.id, "import_discard", { import_id: p.id }, "Discard staged import " + p.id);
            } }, "Discard"));
        }),
        h("h4", null, "2. Models"),
        guide("models", "\"Auto\" lets the router choose the model; \"Manual\" only when you pin it; \"Off\" never."),
        h("table", { className: "sy-table" },
          h("thead", null, h("tr", null, ["Model", "Cost", "Can", "Context", "State"].map(function (t) { return h("th", { key: t, scope: "col" }, t); }))),
          h("tbody", null, (reg.models || []).map(function (m) {
            return h("tr", { key: m.id, "data-sy": "model-" + m.id },
              h("td", null, String(m.id)), h("td", null, String(m.cost)), h("td", null, String(m.can)), h("td", null, String(m.context)),
              h("td", null, h("select", { "data-sy": "state-" + m.id, "aria-label": "State of " + m.id, value: pendState(m), onChange: function (ev) {
                var v = value(ev);
                if (v === m.state) putEdit("res:state:" + m.id, null);
                else resChange("res:state:" + m.id, "set_state", { id: m.id, state: v }, m.id + ": " + m.state + " \u2192 " + v);
              } }, (reg.states || []).map(function (s) { return h("option", { key: s.key, value: s.key }, String(s.label)); })),
                m.note ? h("span", { className: "sy-desc" }, " " + String(m.note)) : null));
          }))),
        h("h4", null, "3. Pools and who uses them"),
        guide("pools", "A pool is an ordered list of models. Binding \"main\" to a pool lets the router choose from it for your chats; lower order is tried first. Check runs on today's state, so create a new pool and apply it before adding models to it."),
        (reg.pools || []).map(function (p) {
          var bound = (p.consumers || [])[0] || "";
          var inPool = (p.models || []).map(function (m) { return m.id; });
          return h("div", { key: p.name, className: "sy-pool", "data-sy": "pool-" + p.name },
            h("p", null, h("strong", null, String(p.name)), " \u00b7 used by ",
              h("select", { "data-sy": "bind-" + p.name, "aria-label": "Who uses " + p.name, value: bound, onChange: function (ev) {
                var v = value(ev);
                if (v === bound) return;
                if (!v) resChange("res:bind:" + bound, "unbind", { consumer: bound }, "Unbind " + bound + " from " + p.name);
                else resChange("res:bind:" + v, "bind", { consumer: v, pool: p.name }, "Bind " + v + " to " + p.name);
              } }, [h("option", { key: "", value: "" }, "not bound")].concat((reg.consumers || []).map(function (c) {
                return h("option", { key: c, value: c }, c === "main" ? "main (your chats)" : String(c));
              })))),
            p.warning ? h("p", { role: "alert", className: "sy-error" }, String(p.warning)) : null,
            h("table", { className: "sy-table" },
              h("thead", null, h("tr", null, ["Order", "Model", ""].map(function (t, i) { return h("th", { key: i, scope: "col" }, t); }))),
              h("tbody", null, (p.models || []).map(function (m) {
                var key = "res:pool:" + p.name + ":" + m.id;
                var pend = edits[0][key];
                return h("tr", { key: m.id },
                  h("td", null, h("input", { type: "number", size: 4, "data-sy": "prio-" + p.name + "-" + m.id, "aria-label": "Order of " + m.id,
                    value: pend && pend.args.args.priority !== undefined ? String(pend.args.args.priority) : String(m.priority), onChange: function (ev) {
                      var v = value(ev);
                      if (v === String(m.priority)) putEdit(key, null);
                      else resChange(key, "pool_add", { pool: p.name, id: m.id, priority: v }, m.id + " in " + p.name + ": order " + m.priority + " \u2192 " + v);
                    } })),
                  h("td", null, String(m.id) + (m.state === "disabled" ? " (off)" : "")),
                  h("td", null, h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "poolrm-" + p.name + "-" + m.id, onClick: function () {
                    resChange(key, "pool_remove", { pool: p.name, id: m.id }, "Remove " + m.id + " from " + p.name);
                  } }, "Remove")));
              }))),
            h("label", null, "Add model ",
              h("select", { "data-sy": "pooladd-" + p.name, value: "", onChange: function (ev) {
                var v = value(ev);
                if (v) resChange("res:pool:" + p.name + ":" + v, "pool_add", { pool: p.name, id: v }, "Add " + v + " to " + p.name);
              } }, [h("option", { key: "", value: "" }, "choose\u2026")].concat((reg.models || []).filter(function (m) { return inPool.indexOf(m.id) < 0; }).map(function (m) {
                return h("option", { key: m.id, value: m.id }, String(m.id));
              })))));
        }),
        h("p", { className: "sy-bar" }, h("label", null, "New pool ",
          h("input", { type: "text", size: 20, "data-sy": "pool-new-name", value: String(newPool.name || ""), onChange: function (ev) {
            var next = Object.assign({}, drafts[0]); next["#pool"] = { name: value(ev) }; drafts[1](next);
          } })),
          h("button", { type: "button", className: "sy-button", "data-sy": "pool-new", onClick: function () {
            var name = String(newPool.name || "").trim();
            if (name) resChange("res:pool_create:" + name, "pool_create", { name: name }, "Create pool " + name);
          } }, "New pool\u2026")),
        h("h4", null, "Router: paid models"),
        guide("paid", "Paid models cost money per request. The router uses one only with its llm.paid permission, a rule for the consumer and a daily budget above 0."),
        h("div", { className: "sy-paid", "data-sy": "paid" },
          h("p", null, String(paid.text || "")),
          h("label", { className: "sy-check" }, h("input", { type: "checkbox", "data-sy": "paid-grant",
            checked: edits[0]["router:grant"] ? edits[0]["router:grant"].op === "module grant" : !!paid.granted, onChange: function (ev) {
              var want = !!(ev && ev.target && ev.target.checked);
              if (want === !!paid.granted) { putEdit("router:grant", null); return; }
              putEdit("router:grant", { op: want ? "module grant" : "module revoke", args: { id: "router", capability: "llm.paid" },
                label: want ? "Let the router use paid models (llm.paid)" : "Stop the router using paid models (llm.paid)" });
            } }), " The router may use paid models (llm.paid)"),
          h("label", null, " Paid from size class ",
            h("select", { "data-sy": "paid-rule", value: edits[0]["router:rule"] ? (edits[0]["router:rule"].args.args.min_tier || "") : String(paid.rule || ""), onChange: function (ev) {
              var v = value(ev);
              if (v === String(paid.rule || "")) { putEdit("router:rule", null); return; }
              if (!v) routerChange("router:rule", "rule_remove", { consumer: paid.consumer }, "No paid rule for " + paid.consumer);
              else routerChange("router:rule", "rule_add", { consumer: paid.consumer, min_tier: v }, "Paid for " + paid.consumer + " from " + v);
            } }, [h("option", { key: "", value: "" }, "never")].concat((paid.tiers || []).map(function (t) { return h("option", { key: t, value: t }, t + " up"); })))),
          h("label", null, " Daily budget ",
            h("input", { type: "number", size: 6, min: 0, "data-sy": "paid-budget",
              value: edits[0]["router:budget"] ? String(edits[0]["router:budget"].args.args.paid_requests_per_day) : String(paid.budget || 0), onChange: function (ev) {
                var v = value(ev);
                if (v === String(paid.budget || 0)) { putEdit("router:budget", null); return; }
                routerChange("router:budget", "budget", { paid_requests_per_day: v }, "Paid budget: " + (paid.budget || 0) + " \u2192 " + v + " a day");
              } }), " requests")));
    }

    function actionForm(a) {
      var mine = drafts[0][a.name] || {};
      return h("span", { className: "sy-cmdrow", "data-sy": "form-" + a.name },
        (a.args || []).map(function (arg) {
          return h("label", { key: arg.name }, String(arg.name) + " ",
            h("input", { type: "text", size: 16, "data-sy": "arg-" + a.name + "-" + arg.name, value: String(mine[arg.name] || ""),
              "aria-label": a.name + " " + arg.name, onChange: function (ev) {
                var next = Object.assign({}, drafts[0]);
                next[a.name] = Object.assign({}, mine);
                next[a.name][arg.name] = String(ev && ev.target ? ev.target.value : "");
                drafts[1](next);
              } }));
        }),
        h("button", { type: "button", className: "sy-button", "data-sy": "add-" + a.name, onClick: function () {
          var values = Object.assign({}, mine);
          var shown = Object.keys(values).map(function (k) { return k + "=" + values[k]; }).join(", ");
          putEdit("action:" + a.name, { op: "module action", args: { id: id, action: a.name, args: values },
            label: a.name + (shown ? " (" + shown + ")" : "") });
        } }, "Add to changes"));
    }

    function runAction(name) {
      api(base + "/actions/" + encodeURIComponent(name)).then(function (d) {
        var next = Object.assign({}, results[0]);
        next[name] = { view: d && d.view };
        results[1](next);
      }, function (e) {
        var next = Object.assign({}, results[0]);
        next[name] = { error: failure(e).text };
        results[1](next);
      });
    }

    function lifeButton(kind, rule) {
      var reasonId = "sy-life-" + kind + "-reason";
      var label = kind === "start" ? "Start" : "Stop";
      rule = rule || {};
      return h("span", { className: "sy-cmdrow", key: kind },
        h("button", { type: "button", className: "sy-button", "data-sy": "life-" + kind, "aria-label": label + " " + id,
          "aria-disabled": rule.allowed ? "false" : "true", "aria-describedby": rule.allowed ? null : reasonId,
          onClick: function () {
            if (rule.allowed) pending[1]({ path: kind === "start" ? "/activate" : "/deactivate", title: label + " " + id, label: label, text: rule.effect });
          } }, label),
        rule.allowed ? null : h("span", { id: reasonId, className: "sy-reason", "data-sy": "life-" + kind + "-reason" }, String(rule.reason || "")));
    }

    function body(x) {
      if (x.key === "results") return resultsBody(x);
      if (x.key === "configuration") {
        return [h("p", { key: "n", className: "sy-help" }, String(x.note || "")), h("div", { key: "t" }, settingsTable(x)),
          (x.undeclared || []).length ? h("p", { key: "u", className: "sy-desc" }, "Set in config.toml but not declared by the module: " + x.undeclared.join(", ")) : null,
          changeForm(x),
          h(Commands, { key: "c", list: x.commands, prefix: "config", copied: copied[1] })];
      }
      if (x.key === "controls") {
        var lc = x.lifecycle || {};
        return [
          h("div", { key: "l", className: "sy-bar", role: "group", "aria-label": "Start or stop " + id }, lifeButton("start", lc.start), lifeButton("stop", lc.stop)),
          h(Confirm, { key: "q", ask: pending[0], onCancel: function () { pending[1](null); }, onConfirm: function () {
            var p = pending[0];
            pending[1](null);
            if (p) lifecycle(p);
          } }),
          life[0] && life[0].unknown ? h("p", { key: "e", role: "alert", className: "sy-error", "data-sy": "life-unknown" },
            "Outcome unknown: " + String(life[0].text).replace(/^Outcome unknown: /, "") + " Refresh to see whether it was applied.") :
            life[0] ? h("p", { key: "e", role: "alert", className: "sy-error", "data-sy": "life-error" }, "Refused: " + life[0].text) : null,
          h("ul", { key: "a", className: "sy-actions" }, (x.actions || []).map(function (a) {
            var done = results[0][a.name];
            return h("li", { key: a.name, "data-sy": "action-" + a.name },
              h("strong", null, String(a.name)), " ",
              h("span", { className: "sy-desc" }, String(a.meaning || "") + (a.changes_state === true ? " Changes state." : a.changes_state === false ? " Only reads." : "")),
              a.button ? h("button", { type: "button", className: "sy-button", "data-sy": "run-" + a.name, "aria-label": "Run " + a.name,
                onClick: function () { runAction(a.name); } }, "Run") : a.form ? actionForm(a) : h("span", { className: "sy-reason" }, String(a.reason || "")),
              h(Command, { text: String(a.command), marker: "cmd-" + a.name, copyMarker: a.name, copied: copied[1] }),
              h(Command, { text: String(a.chat), marker: "chat-" + a.name, copyMarker: "chat-" + a.name, copied: copied[1] }),
              done && done.error ? h("p", { role: "alert", className: "sy-error", "data-sy": "result-" + a.name }, "Refused: " + done.error) :
                done ? h(PanelView, { view: done.view, marker: "result-" + a.name }) : null);
          })),
          h("h4", { key: "h" }, "Done from a terminal"),
          h(Commands, { key: "c", list: x.commands, prefix: "controls", copied: copied[1] })];
      }
      if (x.key === "status") {
        return [h(Fields, { key: "f", fields: x.fields }), (x.panels || []).map(function (p) {
          return h("div", { key: p.name, className: "sy-panel-box", "data-sy": "panel-" + p.name },
            h("h4", null, String(p.name)),
            p.error ? h("p", { role: "alert", className: "sy-error" }, "Could not read this panel: " + p.error) :
              p.text ? h("p", { className: "sy-empty" }, String(p.text)) : h(PanelView, { view: p }));
        })];
      }
      if (x.key === "log") {
        // H6 WP4 (V-7, V-8): the module's audit records and its own log, newest first, then where to read more
        var records = x.records || [], lines = x.lines || [];
        return [
          x.audit_error ? h("p", { key: "ae", role: "alert", className: "sy-error" }, "Could not read the audit records: " + x.audit_error) :
            records.length ? h("div", { key: "a", "data-sy": "log-audit" }, h(Table, { caption: "Audit records about this module, newest first",
              columns: ["When", "What happened", "By"],
              rows: records.map(function (r) { return [String(r.when || ""), String(r.text || ""), String(r.who || "")]; }) })) :
            h("p", { key: "a", className: "sy-empty" }, "No audit records about this module yet."),
          x.log_error ? h("p", { key: "le", role: "alert", className: "sy-error" }, "Could not read the module's log: " + x.log_error) :
            lines.length ? h("div", { key: "l", "data-sy": "log-lines" }, h(Table, { caption: "The module's own log, newest first",
              columns: ["When", "Event", "Details"],
              rows: lines.map(function (r) { return [String(r.when || ""), String(r.event || ""), String(r.text || "")]; }) })) :
            h("p", { key: "l", className: "sy-empty" }, "The module has written no log records yet."),
          h(Commands, { key: "c", list: x.commands, prefix: "log", copied: copied[1] })];
      }
      return h("p", { className: x.available === false ? "sy-empty" : "sy-help" }, String(x.text || ""));
    }

    return h("section", { className: "sy-screen", "aria-labelledby": "sy-screen-h", "data-sy": "screen-" + id },
      back,
      h("h2", { id: "sy-screen-h" }, String(s.id || id)),
      h("p", { className: "sy-summary", "data-sy": "screen-summary" }, String(s.summary || "")),
      h("p", { role: "status", "aria-live": "polite", className: "sy-live", "data-sy": "copied" }, copied[0] ? "Copied: " + copied[0] : ""),
      sections.map(function (x) {
        return h("section", { key: x.key, className: "sy-section", "aria-labelledby": "sy-sec-" + x.key, "data-sy": "section-" + x.key },
          h("h3", { id: "sy-sec-" + x.key }, String(x.title || x.key)), body(x));
      }));
  }

  function CoreScreen(props) {
    var st = useLoad("/core", props.tick, props.settled);
    var copied = useState("");
    if (st.loading && !st.data) return h(Status, { text: "Loading Signalbox core" });
    if (st.error) return h(Status, { text: "Could not load Signalbox core: " + st.error });
    var s = st.data || {};

    function body(x) {
      if (x.key === "configuration") {
        return [h("p", { key: "n", className: "sy-help" }, String(x.note || "")),
          h(Table, { key: "t", caption: "Settings in effect", columns: ["Setting", "Value", "What it means"],
            rows: (x.rows || []).map(function (r) { return [String(r.label), String(r.value), String(r.meaning || "")]; }) }),
          h(Commands, { key: "c", list: x.commands, prefix: "config", copied: copied[1] })];
      }
      if (x.key === "controls") return h(Commands, { list: x.commands, prefix: "controls", copied: copied[1] });
      if (x.key === "status") return h(Fields, { fields: x.fields });
      if (x.key === "results") {
        return h("ul", { className: "sy-commands" }, (x.reports || []).map(function (r) {
          return h("li", { key: r.kind }, h("strong", null, String(r.title) + ": "),
            r.error ? "could not be read (" + r.error + ")" : String(r.headline || ""));
        }));
      }
      if (x.key === "log") {
        var records = x.records || [];
        if (!records.length) return h("p", { className: "sy-empty" }, "No audit records yet.");
        return h(Table, { caption: "Newest audit records", columns: ["When", "What happened", "By"],
          rows: records.map(function (r) { return [String(r.when || ""), String(r.text || ""), String(r.who || "")]; }) });
      }
      return h("p", { className: "sy-help" }, String(x.text || ""));
    }

    return h("section", { className: "sy-screen", "aria-labelledby": "sy-core-h", "data-sy": "screen-core" },
      h("h2", { id: "sy-core-h" }, "Signalbox core"),
      h("p", { className: "sy-summary", "data-sy": "screen-summary" }, String(s.summary || "")),
      h("p", { role: "status", "aria-live": "polite", className: "sy-live", "data-sy": "copied" }, copied[0] ? "Copied: " + copied[0] : ""),
      (s.sections || []).map(function (x) {
        return h("section", { key: x.key, className: "sy-section", "aria-labelledby": "sy-core-" + x.key, "data-sy": "section-" + x.key },
          h("h3", { id: "sy-core-" + x.key }, String(x.title || x.key)), body(x));
      }));
  }

  // --- models area ---
  // Task 7 (spec 2026-12-07, sections 2 and 7): the status strip, then the tabs Models, Subagents, When to switch,
  // History and Settings. A GUI for people who never use a command line: every sentence is the page's own or the
  // view-model's (hermes_signalbox.hermes.models_view), and text from the core is shown only when it holds no
  // command text (plainText). Model names are data and are only ever text nodes. Every change is an ordered set
  // of change-path requests, checked and then applied (checkSteps, applySteps); the sets mirror
  // hermes_signalbox.hermes.models_changes, which is the reference (tests/core/test_models_page_text.py).
  var MODELS_TABS = [["models", "Models"], ["subagents", "Subagents"], ["rules", "When to switch"], ["history", "History"], ["settings", "Settings"]];
  var OP_ACTION = "module action"; // payload
  var OP_GRANT = "module grant"; // payload
  var OP_CONFIG = "config set"; // payload
  var CAP_PAID = "llm.paid"; // payload
  var SUBAGENT_NAME = /^[a-z][a-z0-9_-]{0,31}$/;
  var CATALOG_QUERY = /^[A-Za-z0-9 ._:\/@+-]{0,80}$/;
  var PRICE = /^[0-9]{1,6}(\.[0-9]{1,6})?$/;
  var DOLLARS = /^[0-9]{1,6}(\.[0-9]{1,2})?$/;
  var NAME_RULE = "A subagent name uses lower-case letters, digits, - and _.";
  var DIFFERENT = "Choose a different model.";
  var FULL = "The list holds 20 models; remove one first.";
  var DEEP_LINE = "Hermes decides when to hand research off; Signalbox will decide from a later release.";
  var LATER = "Instances and projects arrive in the next release.";
  var RESEARCH_PURPOSE = "Researches questions that need several passes, sources or long reasoning.";
  var COST_KINDS = [["free", "free"], ["subscribed", "subscription"], ["paid", "paid"], ["self-hosted", "self-hosted"]];
  var STRIP_WORDS = { green: "in use", amber: "switched", red: "failing", grey: "not known" };
  var SEVERITY_WORDS = { info: "Note", warning: "Warning", high: "Needs your reason", critical: "Stops this change" };
  var WAITS = [900, 1800, 3600, 7200, 14400, 43200, 86400];
  var COOLDOWNS = [30, 60, 120, 300, 600, 1800, 3600];
  // Command text never reaches the page: a message from the core that holds any is replaced by the page's own.
  var COMMAND_TEXT = /hermes |signalbox |\/signalbox|--|llm\.paid|llm\.free|\[api\]/;
  var ACTION_WORDS = /\b(pin|budget|rule_add)\b/i;
  // Internal names in core text: a quoted identifier, a pool, a role pool, a consumer, a raw provider/model id.
  var INTERNAL_TEXT = /\x27[^\x27\s]+\x27|\x22[^\x22\s]+\x22|\bpool\b|role-|subagent:|[A-Za-z0-9][\w.-]*\/[\w.:@+-]*\w/i;
  var STALE_TEXT = /changed since it was checked/;
  var EXPIRED_TEXT = /no check .* is open/;
  var STALE = "Something changed since this was checked. Check it again.";
  var EXPIRED = "This check has run out. Check the change again.";
  var NOTED = "The check noted something about this step.";
  var RECHECKED = "Checked again just before it was applied, this step found more than was shown. Look at what it " +
    "found, then apply again. The steps already applied stay as they are; Undo puts each back.";
  // What each finding means, by its code (hermes_signalbox.changes, and the router's and resources' checks), so
  // the page says it in its own words; a code it does not know falls back to the core's text when that is plain.
  var FINDING_WORDS = {
    paid: "Paid models cost money. With this change they are allowed.",
    model_unpriced: "Your conversation's model has no known price, so Hermes won't use it while a daily limit is set. Unless a free model on your list can take over, your chats will be refused.",
    paid_inactive: "Nothing is paid for yet: paid models also need to be allowed and a daily limit above $0.",
    limit_removed: "With no daily limit, paid models are used only as far as the older paid settings allow.",
    cooldown_cleared: "The model is tried again at once. If it fails again, it is left alone again.",
    pool_empty: "No switched-on model is left for this job, so Hermes chooses its model until one is added.",
    switched_off: "This model is switched off; it is used only after you switch it on.",
    unbound: "Signalbox stops choosing the model for this job; Hermes chooses instead.",
    in_use: "This model is still in use. It can come off your list once everything that uses it has another model.",
    relabel_paid: "This model costs money at its provider. Marked this way, Signalbox won't count it toward your daily limit or ask before using it.",
    no_undo: "This step can't be undone from here.",
    check_failed: "Signalbox couldn't check this step. Apply it anyway only if you know what it changes.",
    unchecked: "This step isn't checked before it is applied, and it can't be undone from here.",
    not_requested: "This permission can't be given: the part of Signalbox that would get it doesn't ask for it.",
    policy_denied: "This permission can't be given on this computer.",
    allows: "This gives the permission this step names.",
    any_program: "This lets a part of Signalbox run any program as you.",
    needed_by: "Something else that is running needs this. Apply it anyway only with a reason.",
    needs: "This needs another part of Signalbox that isn't running.",
    restarts: "The part of Signalbox this belongs to restarts to use the new value.",
    next_start: "The new value applies the next time it starts.",
    sensitive: "This setting can't be changed here.",
    cannot_work: "After this change, a part of Signalbox can't do its work. Undo it, or fix what it needs.",
    stops: "This stops a part of Signalbox that can't run without what is taken away.",
    start_effect: "Starting it makes its work active.",
    stop_effect: "Stopping it ends its work until it starts again.",
    removed: "This deletes its data and can't be undone.",
    removed_kept: "This removes it but keeps its data; it can't be undone from here."
  };

  function plainText(text, fallback) {
    var t = String(text || "").trim();
    if (!t) return fallback;
    if (STALE_TEXT.test(t)) return STALE;
    if (EXPIRED_TEXT.test(t)) return EXPIRED;
    return COMMAND_TEXT.test(t) || ACTION_WORDS.test(t) || INTERNAL_TEXT.test(t) ? fallback : t;
  }
  function findingText(x) {
    x = x || {};
    var code = String(x.code || "");
    if (Object.prototype.hasOwnProperty.call(FINDING_WORDS, code)) return FINDING_WORDS[code];
    return plainText(String(x.message || "") + (x.fix ? " " + String(x.fix) : ""), NOTED);
  }
  function plainError(e, fallback) {
    var f = failure(e);
    if (f.unknown) return "No answer came back, so this may have been applied. Refresh to see.";
    if (e && e.status === 503) return "Signalbox isn't reachable right now.";
    return plainText(String(f.text).replace(/^Refused: /, ""), fallback);
  }

  // The change sets, as hermes_signalbox.hermes.models_changes builds them (same order, same keys).
  function modelAction(module, action, args) {
    return { op: OP_ACTION, args: { id: module, action: action, args: args } };
  }
  function rolePool(name) {
    if (typeof name !== "string" || !SUBAGENT_NAME.test(name)) throw new Error(NAME_RULE);
    return "role-" + name; // payload
  }
  function capWord(s) { s = String(s || ""); return s.charAt(0).toUpperCase() + s.slice(1); }
  function useLabel(use) {
    if (use === "primary") return "your primary model";
    return "the " + capWord(String(use).replace(/^subagent:/, "")) + " subagent";
  }
  function addSubagent(name, purpose, modelId, existingPools) {
    var pool = rolePool(name);
    var steps = [];
    if ((existingPools || []).indexOf(pool) < 0) steps.push(modelAction("resources", "pool_create", { name: pool }));
    steps.push(modelAction("resources", "pool_add", { pool: pool, id: modelId }));
    steps.push(modelAction("resources", "bind", { consumer: "subagent:" + name, pool: pool }));
    steps.push(modelAction("workers", "role_set", { name: name, description: purpose, tier: "T5", max_minutes: 60 }));
    return steps;
  }
  function changeSubagentModel(name, oldId, newId) {
    var pool = rolePool(name);
    if (newId === oldId) throw new Error(DIFFERENT);
    return [modelAction("resources", "pool_add", { pool: pool, id: newId }),
      modelAction("resources", "pool_remove", { pool: pool, id: oldId })];
  }
  // W-28: the router chooses only among the main conversation's models, so hand it the list first.
  function makePrimary(modelId) {
    return [modelAction("resources", "use_list", {}), modelAction("router", "primary_set", { id: modelId })];
  }
  // The limit first, then the grant (security review M-2): stopping in between leaves a limit and no paid use.
  function setSpending(centsPerDay, after, paidGranted) {
    var steps = [modelAction("router", "spend_limit", { cents_per_day: centsPerDay, after: after })];
    if (centsPerDay > 0 && !paidGranted) steps.push({ op: OP_GRANT, args: { id: "router", capability: CAP_PAID } });
    return steps;
  }
  function replaceAndRemove(modelId, uses, replacements) {
    var steps = [];
    (uses || []).forEach(function (use) {
      if (!replacements || !Object.prototype.hasOwnProperty.call(replacements, use) || !replacements[use]) {
        throw new Error("Choose a replacement for " + useLabel(use) + ".");
      }
      var next = replacements[use];
      if (next === modelId) throw new Error(DIFFERENT);
      if (use === "primary") steps.push(modelAction("router", "primary_set", { id: next }));
      else changeSubagentModel(use.replace(/^subagent:/, ""), modelId, next).forEach(function (s) { steps.push(s); });
    });
    steps.push(modelAction("resources", "list_remove", { id: modelId }));
    return steps;
  }

  // The reference lists for tests/core/test_models_page_text.py: models_changes's output for the inputs of
  // tests/core/test_models_changes.py. Not used by the page.
  var CHANGE_CASES = {
    add_subagent: /* case: add_subagent */ [
      {"op": "module action", "args": {"id": "resources", "action": "pool_create", "args": {"name": "role-coding"}}},
      {"op": "module action", "args": {"id": "resources", "action": "pool_add", "args": {"pool": "role-coding", "id": "openrouter/qwen/qwen3-coder:free"}}},
      {"op": "module action", "args": {"id": "resources", "action": "bind", "args": {"consumer": "subagent:coding", "pool": "role-coding"}}},
      {"op": "module action", "args": {"id": "workers", "action": "role_set", "args": {"name": "coding", "description": "Writes code", "tier": "T5", "max_minutes": 60}}}
    ],
    change_subagent_model: /* case: change_subagent_model */ [
      {"op": "module action", "args": {"id": "resources", "action": "pool_add", "args": {"pool": "role-coding", "id": "b/new"}}},
      {"op": "module action", "args": {"id": "resources", "action": "pool_remove", "args": {"pool": "role-coding", "id": "a/old"}}}
    ],
    make_primary: /* case: make_primary */ [
      {"op": "module action", "args": {"id": "resources", "action": "use_list", "args": {}}},
      {"op": "module action", "args": {"id": "router", "action": "primary_set", "args": {"id": "openrouter/qwen/qwen3-coder:free"}}}
    ],
    set_spending: /* case: set_spending */ [
      {"op": "module action", "args": {"id": "router", "action": "spend_limit", "args": {"cents_per_day": 500, "after": "free"}}},
      {"op": "module grant", "args": {"id": "router", "capability": "llm.paid"}}
    ],
    replace_and_remove: /* case: replace_and_remove */ [
      {"op": "module action", "args": {"id": "router", "action": "primary_set", "args": {"id": "b/n"}}},
      {"op": "module action", "args": {"id": "resources", "action": "pool_add", "args": {"pool": "role-coding", "id": "c/n"}}},
      {"op": "module action", "args": {"id": "resources", "action": "pool_remove", "args": {"pool": "role-coding", "id": "a/old"}}},
      {"op": "module action", "args": {"id": "resources", "action": "list_remove", "args": {"id": "a/old"}}}
    ]
  };

  function spanWords(seconds) {
    if (seconds < 60) return seconds + (seconds === 1 ? " second" : " seconds");
    if (seconds % 3600 === 0) return seconds / 3600 + (seconds === 3600 ? " hour" : " hours");
    var minutes = Math.round(seconds / 60);
    return minutes + (minutes === 1 ? " minute" : " minutes");
  }
  function dollarText(cents) { return cents % 100 === 0 ? "$" + cents / 100 : "$" + (cents / 100).toFixed(2); }
  function costLabel(key) {
    var hit = COST_KINDS.filter(function (k) { return k[0] === key; })[0];
    return hit ? hit[1] : String(key || "");
  }
  function costKey(label) {
    var hit = COST_KINDS.filter(function (k) { return k[1] === label || k[0] === label; })[0];
    return hit ? hit[0] : "";
  }
  function quotaName(id) {
    return ("model-" + String(id).toLowerCase().replace(/[^a-z0-9._-]+/g, "-")).slice(0, 64); // payload
  }
  function namer(area) {
    var by = {};
    (area.models || []).forEach(function (m) { by[m.id] = String(m.name || m.id); });
    return function (id) { return by[id] || String(id || ""); };
  }

  // One step of a change set in words. The page never shows ops, action names, pools or capability ids.
  // W-15: "1 request a day", not "1 requests a day"; a cost quota reads as dollars.
  function quotaText(limit, metric, period) {
    var n = Number(limit);
    var per = period === "month" ? " a month" : " a day";
    if (metric === "cost_usd") return "$" + (isFinite(n) ? n.toFixed(2) : String(limit)) + per;
    var unit = { requests: "request", tokens: "token" }[metric] || String(metric || "");
    return String(limit) + " " + unit + (n === 1 ? "" : "s") + per;
  }
  function describeStep(step, name) {
    var a = step.args || {};
    if (step.op === OP_GRANT) return "Let Signalbox use paid models";
    if (step.op === OP_CONFIG) {
      return a.key === "cooldown_seconds" ? "Leave a failed model alone for " + spanWords(Number(a.value)) :
        "After a subscription reports its limit, wait " + spanWords(Number(a.value)) + " before trying it again";
    }
    var x = a.args || {};
    var role = capWord(String(x.pool || x.name || "").replace(/^role-/, ""));
    switch (a.action) {
      case "primary_set": return "Make " + name(x.id) + " your primary model";
      case "keep": return "Stay on " + name(x.id) + " until you change it";
      case "back": return "Go back to your primary model at the next request";
      case "spend_limit": return x.cents_per_day > 0 ? "Spend at most " + dollarText(x.cents_per_day) + " a day on paid models, then " +
        (x.after === "ask" ? "stop and ask me" : "stay on free models") : "Turn off the daily limit on paid models";
      case "rules_set": return "Quota rule " + (x.quota ? "on" : "off") + ", failure rule " + (x.failure ? "on" : "off");
      case "use_list": return "Let Signalbox choose from your list";
      case "list_add": return "Put " + name(x.id) + " on your list";
      case "import_provider": return "Load " + String(x.provider || "") + "'s models from models.dev, switched off";
      case "list_edit": return "Change " + name(x.id) + "'s entry on your list";
      case "list_remove": return "Take " + name(x.id) + " off your list";
      case "quota_add": return "Limit " + name(x.scope) + " to " + quotaText(x.limit, x.metric, x.period);
      case "pool_create": return "Set up the " + role + " subagent";
      case "pool_add": return "Give the " + role + " subagent " + name(x.id);
      case "pool_remove": return "Take " + name(x.id) + " from the " + role + " subagent";
      case "bind": return "Connect the " + role + " subagent to its model";
      case "role_set": return "Describe the " + role + " subagent: " + String(x.description || "");
    }
    return "A change to your models";
  }

  function readSeen() {
    try { return (window.localStorage && window.localStorage.getItem("signalbox.models.seen")) || ""; } catch (e) { return ""; }
  }
  function writeSeen(key) {
    try { if (window.localStorage) window.localStorage.setItem("signalbox.models.seen", key); } catch (e) { /* private mode */ }
  }

  // A light always carries its word; the dot is decoration.
  function Light(props) {
    return h("span", { className: "sy-light sy-light-" + (props.light || "grey") },
      h("span", { className: "sy-dot", "aria-hidden": "true" }), " " + String(props.word || ""));
  }
  function Pick(props) {
    return h("button", { type: "button", className: "sy-pick", "data-sy": props.marker, onClick: props.onClick }, String(props.text || ""));
  }
  function field(label, input) { return h("label", { key: label, className: "sy-field" }, h("span", null, label + " "), input); }
  function valueOf(ev) { return String(ev && ev.target ? ev.target.value : ""); }

  function StatusStrip(props) {
    var s = props.strip || {};
    var shown = s.current || s.primary;
    return h("div", { className: "sy-strip" + (props.fresh ? " sy-strip-new" : ""), role: "region", "aria-label": "Model in use",
      "data-sy": "models-strip" },
      h("div", { className: "sy-strip-main" },
        h(Light, { light: s.light, word: STRIP_WORDS[s.light] || STRIP_WORDS.grey }),
        shown ? h("strong", { className: "sy-strip-name", "data-sy": "strip-model" }, props.name(shown)) : null,
        h("span", { className: "sy-strip-text", "data-sy": "strip-sentence" }, String(s.sentence || "")),
        props.fresh ? h("span", { className: "sy-badge", "data-sy": "strip-new" }, "Changed") : null,
        (s.actions || []).map(function (a) {
          return h("button", { type: "button", key: a.id, className: "sy-button", "data-sy": "strip-" + a.id,
            onClick: function () { props.act(a.id); } }, String(a.label || ""));
        }),
        props.fresh ? h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "strip-seen", onClick: props.seen }, "Seen") : null),
      // a hand-off to a subagent is shown, not switched: Signalbox cannot stop a child Hermes started, so no buttons
      (s.second_lines || []).map(function (line, i) {
        return h("p", { key: i, className: "sy-strip-sub", "data-sy": "strip-subagent-" + i }, "⤷ " + String(line.text || ""));
      }));
  }

  function ModelsArea(props) {
    var tab = useState("models");
    var st = useLoad("/models", props.tick, props.settled);
    // The change set on screen: { title, steps, items, error, done, why, busy, token, from, applied, notice }.
    // `from` is the first step still to apply after a set stopped on a fresh finding; `applied` holds the change
    // records of the steps before it.
    var flow = useState(null);
    var seen = useState(readSeen()); // the strip state last looked at
    // Set at once, not on the next render: the change set whose answers count (`flow`, from its token) and
    // whether an apply is on its way (`applying`), so a late answer or a second click does nothing.
    var lock = React.useRef({ flow: 0, applying: false });
    var area = st.data || {};
    var name = namer(area);
    function live(f) { return (f.token || 0) === lock.current.flow; }

    function start(title, steps) {
      var f = { title: title, items: null, error: "", done: null, why: "", busy: false, token: ++lock.current.flow,
        steps: steps.map(function (s, i) { return { key: String(i), op: s.op, args: s.args, label: describeStep(s, name) }; }) };
      flow[1](f);
      checkSteps(f.steps).then(function (items) { if (live(f)) flow[1](Object.assign({}, f, { items: items })); },
        function (e) { if (live(f)) flow[1](Object.assign({}, f, { error: plainError(e, "This change couldn't be checked. Try again.") })); });
    }
    function close() {
      lock.current.flow++;
      flow[1](null);
    }
    function apply() {
      var f = flow[0];
      if (!f || !f.items || f.busy || lock.current.applying) return;
      var from = f.from || 0;
      var rest = f.items.slice(from);
      var v = verdict({ items: rest });
      var why = String(f.why || "").trim();
      if (v.none || (v.anyway && why.length < 5)) return;
      var applied = (f.applied || []).slice();
      var done = [];
      lock.current.applying = true;
      flow[1](Object.assign({}, f, { busy: true, error: "" }));
      applySteps(rest, why, done, true).then(function () {
        lock.current.applying = false;
        if (live(f)) flow[1](Object.assign({}, f, { busy: false, done: applied.concat(done), error: "", notice: "" }));
        props.refresh();
      }, function (e) {
        lock.current.applying = false;
        if (done.length) props.refresh();
        if (!live(f)) return;
        if (e && e.escalated) {
          // a step found more than the person saw: show what it found and wait for a new Apply
          var at = from + e.step;
          var items = f.items.slice();
          items[at] = Object.assign({}, items[at], { check: e.fresh });
          flow[1](Object.assign({}, f, { busy: false, items: items, from: at, applied: applied.concat(done), error: "",
            why: e.fresh.next === "apply anyway" ? "" : f.why, notice: RECHECKED }));
          return;
        }
        flow[1](Object.assign({}, f, { busy: false, done: applied.concat(done), error: plainError(e, "This change wasn't applied.") }));
      });
    }
    function undo(i) {
      var f = flow[0];
      var key = f && f.done ? "done" : "applied";
      var ch = f && f[key] && f[key][i];
      if (!ch) return;
      undoOne(ch.id).then(function () {
        var list = f[key].slice();
        list[i] = Object.assign({}, ch, { undone: true, can_undo: false });
        var next = Object.assign({}, f);
        next[key] = list;
        if (live(f)) flow[1](next);
        props.refresh();
      }, function (e) { if (live(f)) flow[1](Object.assign({}, f, { error: plainError(e, "That step couldn't be undone.") })); });
    }
    function appliedList(f, list) {
      return h("ul", null, list.map(function (ch, i) {
        return h("li", { key: ch.id || i }, f.steps[i] ? f.steps[i].label : "A change to your models", ch.undone ? " (undone) " : " ",
          ch.can_undo ? h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "models-undo-" + i,
            onClick: function () { undo(i); } }, "Undo") : null);
      }));
    }

    function changePanel() {
      var f = flow[0];
      if (!f) return null;
      var from = f.from || 0;
      var applied = f.applied || [];
      var v = f.items ? verdict({ items: f.items.slice(from) }) : { none: false, anyway: false };
      var why = String(f.why || "");
      var closeButton = h("button", { type: "button", className: "sy-button", "data-sy": "models-cancel", onClick: close },
        f.done ? "Close" : "Cancel");
      if (f.done) {
        return h("div", { className: "sy-models-change", role: "group", "aria-label": f.title, "data-sy": "models-change" },
          h("h3", null, f.title),
          h("p", { role: "status", className: "sy-summary" }, f.error ? "It stopped before the end. These steps were applied:" : "Applied."),
          f.done.length ? appliedList(f, f.done) : null,
          f.error ? h("p", { role: "alert", className: "sy-error", "data-sy": "models-change-error" }, f.error) : null,
          h("div", { className: "sy-bar" }, closeButton));
      }
      return h("div", { className: "sy-models-change", role: "group", "aria-label": f.title, "data-sy": "models-change" },
        h("h3", null, f.title),
        applied.length ? h("div", { "data-sy": "models-applied" },
          h("p", { className: "sy-summary" }, "Already applied:"), appliedList(f, applied)) : null,
        f.notice ? h("p", { role: "alert", className: "sy-reason", "data-sy": "models-recheck-note" }, f.notice) : null,
        h("ol", { start: from + 1 }, f.steps.slice(from).map(function (s, k) {
          var it = f.items && f.items[from + k];
          var found = it ? (it.check.findings || []) : [];
          return h("li", { key: s.key }, s.label,
            !it ? null : found.length ? h("ul", null, found.map(function (x, j) {
              return h("li", { key: j, className: "sy-sev-" + x.severity }, (SEVERITY_WORDS[x.severity] || "Note") + ": " + findingText(x));
            })) : h("span", { className: "sy-desc" }, "Nothing to note."));
        })),
        !f.items && !f.error ? h(Status, { text: "Checking…" }) : null,
        f.error ? h("p", { role: "alert", className: "sy-error", "data-sy": "models-change-error" }, f.error) : null,
        v.none ? h("p", { role: "alert", className: "sy-error" }, "This change can't be applied. Cancel it, or change what the check names.") : null,
        h("p", { className: "sy-help" }, "Nothing changes until you press Apply. Steps that can be undone get an Undo button here and in History."),
        h("div", { className: "sy-bar" },
          f.items && !v.none && v.anyway ? field("Why apply it anyway? (kept with the change)",
            h("input", { type: "text", size: 40, "data-sy": "models-reason", value: why,
              onChange: function (ev) { flow[1](Object.assign({}, f, { why: valueOf(ev) })); } })) : null,
          f.items && !v.none ? h("button", { type: "button", className: "sy-button", "data-sy": "models-apply",
            "aria-disabled": f.busy || (v.anyway && why.trim().length < 5) ? "true" : "false", onClick: apply },
            f.busy ? "Applying…" : v.anyway ? "Apply anyway" : "Apply") : null,
          closeButton));
    }

    var section = function () {
      return h("section", { className: "sy-models", "aria-labelledby": "sy-models-h", "data-sy": "models-area" },
        h("h2", { id: "sy-models-h" }, "Models"), Array.prototype.slice.call(arguments));
    };
    if (st.loading && !st.data) return section(h(Status, { key: "l", text: "Loading your models" }));
    if (st.error && !st.data) return section(h("p", { key: "e", role: "alert", className: "sy-error" }, "This page can't reach Signalbox right now. Refresh to try again."));
    var strip = area.strip || {};
    var fresh = !!strip.key && strip.key !== seen[0] && ["", "in_use", "no_primary"].indexOf(String(strip.code || "")) < 0;
    var shared = { area: area, name: name, start: start, tick: props.tick, refresh: props.refresh,
      go: function (t) { tab[1](t); } };
    var current = MODELS_TABS.filter(function (t) { return t[0] === tab[0]; })[0] || MODELS_TABS[0];
    var body = { models: ModelsTab, subagents: SubagentsTab, rules: RulesTab, history: HistoryTab, settings: SettingsTab }[current[0]];
    return section(
      h(StatusStrip, { key: "s", strip: strip, name: name, fresh: fresh,
        seen: function () { seen[1](strip.key); writeSeen(strip.key); },
        act: function (id) {
          if (id === "keep") start("Keep " + name(strip.current), [modelAction("router", "keep", { id: strip.current })]);
          else start("Back to your primary now", [modelAction("router", "back", {})]);
        } }),
      (area.notes || []).map(function (n, i) {
        return h("p", { key: "n" + i, role: "status", className: "sy-help", "data-sy": "models-note-" + i }, String(n));
      }),
      h("div", { key: "t", role: "tablist", "aria-label": "Models area", className: "sy-tabs sy-models-tabs", "data-sy": "models-tabs" },
        MODELS_TABS.map(function (t) {
          return h("button", { type: "button", role: "tab", key: t[0], id: "sy-mtab-" + t[0], "data-sy": "mtab-" + t[0],
            "aria-selected": current[0] === t[0] ? "true" : "false", "aria-controls": "sy-models-panel",
            onClick: function () { tab[1](t[0]); } }, t[1]);
        })),
      h("div", { key: "c" }, changePanel()),
      h("div", { key: "p", role: "tabpanel", id: "sy-models-panel", "aria-labelledby": "sy-mtab-" + current[0], className: "sy-models-panel" },
        h(body, shared)));
  }

  // Models tab (spec 7.2): the short list, Make primary per row, a menu per row, Add a model.
  function ModelsTab(props) {
    var open = useState(null);   // the model whose menu is open
    var drafts = useState({});   // model id -> what is typed in its menu
    var ask = useState(null);    // a removal waiting for the operator's yes
    var adding = useState(false);
    var models = props.area.models || [];
    var full = models.length >= 20;
    function draft(id) { return drafts[0][id] || {}; }
    function put(id, key, value) {
      var next = Object.assign({}, drafts[0]);
      next[id] = Object.assign({}, draft(id));
      next[id][key] = value;
      if (key !== "error") next[id].error = "";
      drafts[1](next);
    }

    function saveCost(m) {
      var d = draft(m.id);
      var kind = d.cost_kind || costKey(m.cost);
      var args = { id: m.id, cost_kind: kind };
      var pIn = String(d.price_input || "").trim(), pOut = String(d.price_output || "").trim();
      if (pIn || pOut) {
        if (!pIn || !pOut) { put(m.id, "error", "Enter both prices, input and output, or neither."); return; }
        if (!PRICE.test(pIn) || !PRICE.test(pOut)) { put(m.id, "error", "A price is a number of US dollars per million tokens."); return; }
        args.price_input = pIn;
        args.price_output = pOut;
      }
      props.start("Change how " + m.name + " is paid for", [modelAction("resources", "list_edit", args)]);
    }
    function remove(m) {
      var d = draft(m.id);
      var steps;
      try { steps = replaceAndRemove(m.id, m.uses || [], d.replace || {}); } catch (e) { put(m.id, "error", e.message); return; }
      props.start("Remove " + m.name, steps);
    }
    function usedSentence(m) {
      var parts = (m.uses || []).map(function (u) {
        return u === "primary" ? "your primary" : "the " + capWord(u.replace(/^subagent:/, "")) + " subagent's model";
      });
      var joined = parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts[0];
      return m.name + " is " + joined + ". Choose what replaces it in each place; the replacement and the removal are one change.";
    }

    function menu(m) {
      var d = draft(m.id);
      var kind = d.cost_kind || costKey(m.cost);
      var others = models.filter(function (o) { return o.id !== m.id && o.state !== "disabled"; });
      return h("div", { className: "sy-row-menu", id: "sy-menu-" + m.id, "data-sy": "menu-" + m.id },
        h("div", { className: "sy-bar" },
          field("Good at", h("input", { type: "text", size: 30, "data-sy": "goodat-" + m.id, value: d.good_at !== undefined ? d.good_at : m.good_at,
            onChange: function (ev) { put(m.id, "good_at", valueOf(ev)); } })),
          h("button", { type: "button", className: "sy-button", "data-sy": "goodat-save-" + m.id, onClick: function () {
            var v = String(d.good_at !== undefined ? d.good_at : "").trim();
            if (!v || v === m.good_at) { put(m.id, "error", "Type a few words about what it is good at first."); return; }
            props.start("Change what " + m.name + " is good at", [modelAction("resources", "list_edit", { id: m.id, good_at: v })]);
          } }, "Save")),
        h("div", { className: "sy-bar" },
          field("How it is paid for", h("select", { "data-sy": "cost-" + m.id, value: kind, onChange: function (ev) { put(m.id, "cost_kind", valueOf(ev)); } },
            COST_KINDS.map(function (k) { return h("option", { key: k[0], value: k[0] }, k[1]); }))),
          kind === "paid" ? [
            field("Input, $ per million tokens", h("input", { key: "i", type: "text", inputMode: "decimal", size: 8, "data-sy": "price-in-" + m.id,
              value: String(d.price_input || ""), onChange: function (ev) { put(m.id, "price_input", valueOf(ev)); } })),
            field("Output, $ per million tokens", h("input", { key: "o", type: "text", inputMode: "decimal", size: 8, "data-sy": "price-out-" + m.id,
              value: String(d.price_output || ""), onChange: function (ev) { put(m.id, "price_output", valueOf(ev)); } }))] : null,
          h("button", { type: "button", className: "sy-button", "data-sy": "cost-save-" + m.id, onClick: function () { saveCost(m); } }, "Save")),
        kind === "paid" ? h("p", { className: "sy-help" }, "A paid model needs its price when Signalbox doesn't know it, so its spend counts toward your daily limit.") : null,
        h(QuotaForm, { model: m, start: props.start }),
        h("div", { className: "sy-bar sy-remove" },
          (m.uses || []).length ? [
            h("p", { key: "u", className: "sy-reason", "data-sy": "uses-" + m.id }, usedSentence(m)),
            (m.uses || []).map(function (u) {
              var chosen = (d.replace || {})[u] || "";
              return field("Instead, for " + useLabel(u), h("select", { key: u, "data-sy": "replace-" + m.id + "-" + u, value: chosen,
                onChange: function (ev) { put(m.id, "replace", Object.assign({}, d.replace || {}, (function () { var o = {}; o[u] = valueOf(ev); return o; })())); } },
                [h("option", { key: "", value: "" }, "choose…")].concat(others.map(function (o) { return h("option", { key: o.id, value: o.id }, o.name); }))));
            }),
            h("button", { type: "button", key: "r", className: "sy-button", "data-sy": "remove-" + m.id, onClick: function () { remove(m); } }, "Replace and remove")] :
            h("button", { type: "button", className: "sy-button", "data-sy": "remove-" + m.id, onClick: function () {
              ask[1]({ id: m.id, title: "Remove " + m.name, label: "Remove", text: "It is switched off and taken off your list. Undo in History puts it back." });
            } }, "Remove from my list")),
        d.error ? h("p", { role: "alert", className: "sy-error", "data-sy": "menu-error-" + m.id }, d.error) : null);
    }

    return h("div", { "data-sy": "models-tab" },
      models.length ? h("table", { className: "sy-table sy-models-table" },
        h("caption", { className: "sy-caption" }, "Your models"),
        h("thead", null, h("tr", null, ["Light", "Model", "Good at", "Cost", "Today", ""].map(function (c, i) {
          return h("th", { scope: "col", key: i }, c);
        }))),
        h("tbody", null, models.map(function (m) {
          var isOpen = open[0] === m.id;
          var rows = [h("tr", { key: m.id, "data-sy": "model-row-" + m.id },
            h("td", { className: "sy-nowrap" }, h(Light, { light: m.light, word: m.light_word })),
            h("th", { scope: "row" }, h("span", { className: "sy-name" }, m.name),
              m.primary ? h("span", { className: "sy-badge sy-tag", "data-sy": "primary-tag" }, " primary") : null,
              h("span", { className: "sy-desc" }, String(m.provider || ""))),
            h("td", null, String(m.good_at || "")),
            h("td", null, String(m.cost || "")),
            h("td", null, String(m.today || "")),
            h("td", { className: "sy-nowrap" },
              !m.primary && m.state !== "disabled" ? h("button", { type: "button", className: "sy-button", "data-sy": "primary-" + m.id,
                "aria-label": "Make " + m.name + " primary",
                onClick: function () { props.start("Make " + m.name + " your primary", makePrimary(m.id)); } }, "Make primary") : null,
              " ",
              h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "more-" + m.id, "aria-label": "More for " + m.name,
                "aria-expanded": isOpen ? "true" : "false", "aria-controls": "sy-menu-" + m.id,
                onClick: function () { open[1](isOpen ? null : m.id); } }, "More")))];
          if (isOpen) rows.push(h("tr", { key: m.id + "#menu" }, h("td", { colSpan: 6 }, menu(m))));
          return rows;
        }))) : h("p", { className: "sy-empty" }, "No models on your list yet. Add one to start."),
      h("p", { className: "sy-bar" },
        h("span", { className: "sy-desc", "data-sy": "models-count" }, models.length + " of 20"),
        h("button", { type: "button", className: "sy-button", "data-sy": "add-model", "aria-expanded": adding[0] ? "true" : "false",
          onClick: function () { adding[1](!adding[0]); } }, "Add a model")),
      adding[0] ? (full ? h("p", { role: "alert", className: "sy-error", "data-sy": "models-full" }, FULL) :
        h(AddModel, { area: props.area, start: props.start, done: function () { adding[1](false); } })) : null,
      h(Confirm, { ask: ask[0], onCancel: function () { ask[1](null); }, onConfirm: function () {
        var a = ask[0];
        ask[1](null);
        if (a) props.start(a.title, [modelAction("resources", "list_remove", { id: a.id })]);
      } }));
  }

  // A quota on one model, through the meter: when it is used up, the quota rule moves to the fallback.
  function QuotaForm(props) {
    var d = useState({ limit: "", metric: "requests", period: "day", error: "" });
    var m = props.model;
    function set(key, value) { var next = Object.assign({}, d[0]); next[key] = value; next.error = ""; d[1](next); }
    return h("div", { className: "sy-bar", "data-sy": "quota-" + m.id },
      field("Quota: at most", h("input", { type: "text", inputMode: "decimal", size: 8, "data-sy": "quota-limit-" + m.id, value: d[0].limit,
        onChange: function (ev) { set("limit", valueOf(ev)); } })),
      h("select", { "aria-label": "Counted in", "data-sy": "quota-metric-" + m.id, value: d[0].metric, onChange: function (ev) { set("metric", valueOf(ev)); } },
        [["requests", "requests"], ["tokens", "tokens"], ["cost_usd", "dollars"]].map(function (o) { return h("option", { key: o[0], value: o[0] }, o[1]); })),
      h("select", { "aria-label": "Per", "data-sy": "quota-period-" + m.id, value: d[0].period, onChange: function (ev) { set("period", valueOf(ev)); } },
        [["day", "a day"], ["month", "a month"]].map(function (o) { return h("option", { key: o[0], value: o[0] }, o[1]); })),
      h("button", { type: "button", className: "sy-button", "data-sy": "quota-save-" + m.id, onClick: function () {
        var limit = String(d[0].limit || "").trim();
        if (!PRICE.test(limit) || !(parseFloat(limit) > 0)) { set("error", "Enter how much, as a number above 0."); return; }
        props.start("Set a quota for " + m.name, [modelAction("meter", "quota_add",
          { name: quotaName(m.id), scope: m.id, metric: d[0].metric, period: d[0].period, limit: limit })]);
      } }, "Set the quota"),
      d[0].error ? h("p", { role: "alert", className: "sy-error" }, d[0].error) : null);
  }

  // Add a model: a picker over the catalogue of the providers set up in Hermes.
  function AddModel(props) {
    var q = useState("");
    var res = useState(null);  // { rows, offset, more } | { loading } | { error }
    var pick = useState(null); // the catalogue row chosen
    var form = useState({});   // good_at, cost_kind, price_input, price_output
    var err = useState("");
    var listed = (props.area.models || []).map(function (m) { return m.id; });
    function search(offset) {
      var text = String(q[0] || "");
      if (!CATALOG_QUERY.test(text)) { err[1]("The search can use letters, numbers, spaces and . _ : / @ + - (80 at most)."); return; }
      err[1]("");
      res[1]({ loading: true });
      api("/models/catalog?query=" + encodeURIComponent(text) + "&offset=" + offset).then(function (d) { res[1](d || { rows: [] }); },
        function (e) { res[1]({ error: plainError(e, "The catalogue can't be shown right now.") }); });
    }
    function setForm(key, value) { var next = Object.assign({}, form[0]); next[key] = value; form[1](next); err[1](""); }
    var row = pick[0];
    if (row) {
      var kind = form[0].cost_kind || row.cost_class || "free";
      // A paid model with no known price, or a free-listed one (its catalogue price is 0 / 0) chosen as paid,
      // needs its prices: Signalbox would otherwise refuse it, so the page asks up front.
      var needed = kind === "paid" && (!row.priced || row.cost_class !== "paid");
      var add = function () {
        var args = { id: row.id };
        var good = String(form[0].good_at || "").trim();
        var pIn = String(form[0].price_input || "").trim(), pOut = String(form[0].price_output || "").trim();
        if (good) args.good_at = good;
        if (kind !== row.cost_class) args.cost_kind = kind;
        if (pIn || pOut || needed) {
          if (!pIn || !pOut) { err[1](needed ? "Enter its price per million tokens, input and output, to add it as paid." : "Enter both prices, input and output, or neither."); return; }
          if (!PRICE.test(pIn) || !PRICE.test(pOut)) { err[1]("A price is a number of US dollars per million tokens."); return; }
          args.price_input = pIn;
          args.price_output = pOut;
        }
        props.start("Add " + row.name, [modelAction("resources", "list_add", args)]);
        props.done();
      };
      return h("div", { className: "sy-add-model", role: "group", "aria-label": "Add " + row.name, "data-sy": "add-form" },
        h("h3", null, "Add " + row.name),
        h("p", { className: "sy-desc" }, String(row.provider || "") + " · " + costLabel(row.cost_class)),
        h("div", { className: "sy-bar" },
          field("Good at", h("input", { type: "text", size: 30, "data-sy": "add-goodat", value: String(form[0].good_at || ""),
            placeholder: "leave empty to use the catalogue's tags", onChange: function (ev) { setForm("good_at", valueOf(ev)); } })),
          field("How it is paid for", h("select", { "data-sy": "add-cost", value: kind, onChange: function (ev) { setForm("cost_kind", valueOf(ev)); } },
            COST_KINDS.map(function (k) { return h("option", { key: k[0], value: k[0] }, k[1]); })))),
        kind === "paid" ? h("div", { className: "sy-bar" },
          field("Input, $ per million tokens", h("input", { type: "text", inputMode: "decimal", size: 8, "data-sy": "add-price-in",
            value: String(form[0].price_input || ""), onChange: function (ev) { setForm("price_input", valueOf(ev)); } })),
          field("Output, $ per million tokens", h("input", { type: "text", inputMode: "decimal", size: 8, "data-sy": "add-price-out",
            value: String(form[0].price_output || ""), onChange: function (ev) { setForm("price_output", valueOf(ev)); } })),
          h("span", { className: "sy-desc", "data-sy": "add-price-note" }, needed ? "Signalbox doesn't know this model's price. Enter it so its spend counts toward your daily limit." :
            "Its catalogue price is used unless you enter your own.")) : null,
        err[0] ? h("p", { role: "alert", className: "sy-error", "data-sy": "add-error" }, err[0]) : null,
        h("div", { className: "sy-bar" },
          h("button", { type: "button", className: "sy-button", "data-sy": "add-submit", onClick: add }, "Add to my list"),
          h("button", { type: "button", className: "sy-button", "data-sy": "add-back", onClick: function () { pick[1](null); form[1]({}); } }, "Back to the results")));
    }
    var r = res[0];
    return h("div", { className: "sy-add-model", role: "group", "aria-label": "Add a model", "data-sy": "add-model-picker" },
      h("div", { className: "sy-bar" },
        field("Search the catalogue", h("input", { type: "search", size: 30, "data-sy": "catalog-query", value: q[0],
          onChange: function (ev) { q[1](valueOf(ev)); },
          onKeyDown: function (ev) { if (ev && ev.key === "Enter") search(0); } })),
        h("button", { type: "button", className: "sy-button", "data-sy": "catalog-search", onClick: function () { search(0); } }, "Search")),
      h("p", { className: "sy-help" }, (r && Array.isArray(r.providers) && r.providers.length ?
        "Models of the provider your conversation uses (" + r.providers.join(", ") + ")." :
        "Models of the provider your conversation uses.") + " Adding one switches it on and puts it on your list."),
      err[0] ? h("p", { role: "alert", className: "sy-error", "data-sy": "catalog-error" }, err[0]) : null,
      !r ? null : r.loading ? h(Status, { text: "Searching…" }) : r.error ? h("p", { role: "alert", className: "sy-error" }, r.error) :
        // W-6: say why the list is empty, and offer to load the provider's models from models.dev
        Array.isArray(r.providers) && !r.providers.length ? h("p", { className: "sy-empty", "data-sy": "catalog-no-conversation" },
          "Send one chat message first, so Signalbox learns which provider your conversation uses.") :
        (r.unloaded || []).length && !(r.rows || []).length ? h("div", { "data-sy": "catalog-unloaded" },
          (r.unloaded || []).map(function (p) {
            return h("p", { key: p, className: "sy-empty" }, "Signalbox has no models for " + String(p) + " yet. ",
              h("button", { type: "button", className: "sy-button", "data-sy": "catalog-load-" + p, onClick: function () {
                props.start("Load " + String(p) + "'s models", [modelAction("resources", "import_provider", { provider: String(p) })]);
              } }, "Load " + String(p) + "'s models"));
          })) :
        !(r.rows || []).length ? h("p", { className: "sy-empty" }, "No models match.") : h("div", null,
          h("table", { className: "sy-table" },
            h("caption", { className: "sy-caption" }, "Models you can add"),
            h("thead", null, h("tr", null, ["Model", "Provider", "Cost", "Context", ""].map(function (c, i) { return h("th", { scope: "col", key: i }, c); }))),
            h("tbody", null, (r.rows || []).map(function (c) {
              var on = listed.indexOf(c.id) >= 0;
              return h("tr", { key: c.id },
                h("th", { scope: "row" }, h("span", { className: "sy-name" }, String(c.name || c.id)), h("span", { className: "sy-desc" }, String(c.id))),
                h("td", null, String(c.provider || "")),
                h("td", null, costLabel(c.cost_class) + (c.cost_class === "paid" && !c.priced ? " (price not known)" : "")),
                h("td", null, typeof c.context === "number" ? (c.context >= 1000 ? Math.round(c.context / 1000) + "k tokens" : c.context + " tokens") : ""),
                h("td", null, on ? h("span", { className: "sy-desc" }, "On your list") : h("button", { type: "button", className: "sy-button",
                  "data-sy": "catalog-pick-" + c.id, "aria-label": "Choose " + String(c.name || c.id),
                  onClick: function () { pick[1](c); form[1]({}); err[1](""); } }, "Choose")));
            }))),
          r.more ? h("button", { type: "button", className: "sy-button", "data-sy": "catalog-more",
            onClick: function () { search((r.offset || 0) + 50); } }, "More") : null));
  }

  // Subagents tab (spec 7.3): one row per job, Change from the short list, Add a subagent.
  function SubagentsTab(props) {
    var changing = useState(null); // the subagent whose model is being changed
    var choice = useState("");
    var form = useState({ name: "", purpose: "", model: "" });
    var err = useState("");
    var subs = props.area.subagents || [];
    var models = (props.area.models || []).filter(function (m) { return m.state !== "disabled"; });
    // the pools that exist, by name (also an empty or unbound one); unknown when they couldn't be read, and then
    // no subagent change is offered, since the page could not tell which pools to create
    var known = Array.isArray(props.area.pool_names);
    var pools = known ? props.area.pool_names : [];
    var research = subs.some(function (s) { return s.name === "research"; });
    function setForm(key, value) { var next = Object.assign({}, form[0]); next[key] = value; form[1](next); err[1](""); }
    function modelSelect(marker, value, onChange, skip) {
      return h("select", { "data-sy": marker, value: value, "aria-label": "Model", onChange: function (ev) { onChange(valueOf(ev)); } },
        [h("option", { key: "", value: "" }, "choose…")].concat(models.filter(function (m) { return m.id !== skip; }).map(function (m) {
          return h("option", { key: m.id, value: m.id }, m.name + " (" + m.cost + ")");
        })));
    }
    function change(s) {
      var next = choice[0];
      var steps;
      if (!next) { err[1]("Choose its new model."); return; }
      try {
        steps = s.model_id ? changeSubagentModel(s.name, s.model_id, next) : addSubagent(s.name, s.purpose, next, pools).slice(0, -1);
      } catch (e) { err[1](e.message); return; }
      changing[1](null);
      props.start("Change the " + s.label + " subagent's model", steps);
    }
    function add() {
      var f = form[0];
      var name = String(f.name || "").trim(), purpose = String(f.purpose || "").trim();
      var steps;
      if (!purpose) { err[1]("Say in one sentence what it is for."); return; }
      if (!f.model) { err[1]("Choose its model."); return; }
      try { steps = addSubagent(name, purpose, f.model, pools); } catch (e) { err[1](e.message); return; }
      props.start("Add the " + capWord(name) + " subagent", steps);
      form[1]({ name: "", purpose: "", model: "" });
    }
    return h("div", { "data-sy": "subagents-tab" },
      subs.length ? h("table", { className: "sy-table" },
        h("caption", { className: "sy-caption" }, "Your subagents"),
        h("thead", null, h("tr", null, ["Job", "What it is for", "Model", "Cost", ""].map(function (c, i) { return h("th", { scope: "col", key: i }, c); }))),
        h("tbody", null, subs.map(function (s) {
          var open = changing[0] === s.name;
          return h("tr", { key: s.name, "data-sy": "subagent-" + s.name },
            h("th", { scope: "row" }, String(s.label || s.name)),
            h("td", null, String(s.purpose || "")),
            h("td", null, String(s.model || "")),
            h("td", null, String(s.cost || "")),
            h("td", null, s.persona ? h("span", { className: "sy-desc" }, "Changed with projects, in the next release") : !known ? null : open ? h("span", { className: "sy-bar" },
              modelSelect("change-model-" + s.name, choice[0], function (v) { choice[1](v); err[1](""); }, s.model_id),
              h("button", { type: "button", className: "sy-button", "data-sy": "change-apply-" + s.name, onClick: function () { change(s); } }, "Use this model"),
              h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "change-cancel-" + s.name, onClick: function () { changing[1](null); } }, "Cancel")) :
              h("button", { type: "button", className: "sy-button", "data-sy": "change-" + s.name, "aria-label": "Change the " + String(s.label || s.name) + " subagent's model",
                onClick: function () { changing[1](s.name); choice[1](""); err[1](""); } }, "Change")));
        }))) : h("p", { className: "sy-empty" }, "No subagents yet."),
      !known ? h("p", { role: "status", className: "sy-help", "data-sy": "subagents-unknown" },
        "Subagents can't be added or changed until Signalbox can read which models they use. Refresh to try again.") :
      h("div", { className: "sy-add-model", role: "group", "aria-label": "Add a subagent", "data-sy": "subagent-add" },
        h("h3", null, "Add a subagent"),
        research ? null : h("p", { className: "sy-help", "data-sy": "research-offer" }, "A Research subagent is offered first: the deep work rule in When to switch hands research to it. ",
          h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "research-fill",
            onClick: function () { form[1]({ name: "research", purpose: RESEARCH_PURPOSE, model: form[0].model }); err[1](""); } }, "Fill in the Research subagent")),
        h("div", { className: "sy-bar" },
          field("Name", h("input", { type: "text", size: 16, "data-sy": "subagent-name", value: form[0].name, onChange: function (ev) { setForm("name", valueOf(ev)); } })),
          field("What it is for", h("input", { type: "text", size: 40, "data-sy": "subagent-purpose", value: form[0].purpose, onChange: function (ev) { setForm("purpose", valueOf(ev)); } })),
          field("Its model", modelSelect("subagent-model", form[0].model, function (v) { setForm("model", v); }, null)),
          h("button", { type: "button", className: "sy-button", "data-sy": "subagent-submit", onClick: add }, "Add the subagent")),
        h("p", { className: "sy-help" }, NAME_RULE + " The sentence about what it is for is what Hermes reads when it chooses a subagent.")),
      err[0] ? h("p", { role: "alert", className: "sy-error", "data-sy": "subagent-error" }, err[0]) : null);
  }

  // When to switch (spec 7.4): four sentences, each with a switch and values to click.
  function RulesTab(props) {
    var edit = useState(null);  // the value being edited: "wait", "cooldown" or "amount"
    var val = useState({});     // what is typed or chosen in that editor
    var menu = useState(false); // Add a rule
    var note = useState("");
    var quotaFor = useState(false);
    var rules = props.area.rules || {};
    var quota = rules.quota || {}, deep = rules.deep_work || {}, fail = rules.failure || {}, spend = rules.spending || {};
    var primary = (props.area.models || []).filter(function (m) { return m.primary; })[0];
    function rulesSet(q, f) {
      props.start("Change the quota and failure rules", [modelAction("router", "rules_set", { quota: !!q, failure: !!f })]);
    }
    function setVal(key, value) { var next = Object.assign({}, val[0]); next[key] = value; next.error = ""; val[1](next); }
    function open(which) { edit[1](which); val[1]({}); note[1](""); }
    function sw(key, on, label, toggle, reason) {
      return h("button", { type: "button", role: "switch", className: "sy-switch", "aria-checked": on ? "true" : "false", "aria-label": label,
        "aria-disabled": reason ? "true" : "false", title: reason || null, "data-sy": "rule-switch-" + key,
        onClick: function () { if (!reason) toggle(); } }, on ? "On" : "Off");
    }
    function lines(rule, skipHelp) {
      return [
        skipHelp ? null : (rule.help || []).map(function (t, i) { return h("p", { key: "h" + i, className: "sy-help" }, String(t)); }),
        rule.last_acted ? h("p", { key: "l", className: "sy-desc" }, "Last acted at " + String(rule.last_acted) + ".") : null,
        rule.blocked_by ? h("p", { key: "b", className: "sy-reason", "data-sy": "rule-blocked" }, String(rule.blocked_by)) : null];
    }
    function seconds(which, list, current, key, title) {
      var options = list.indexOf(current) < 0 && current ? list.concat([current]).sort(function (a, b) { return a - b; }) : list;
      var chosen = Number(val[0].value || current || list[0]);
      return h("div", { className: "sy-bar", "data-sy": "edit-" + which },
        h("select", { "aria-label": title, "data-sy": "edit-" + which + "-value", value: String(chosen), onChange: function (ev) { setVal("value", valueOf(ev)); } },
          options.map(function (s) { return h("option", { key: s, value: String(s) }, spanWords(s)); })),
        h("button", { type: "button", className: "sy-button", "data-sy": "edit-" + which + "-save", onClick: function () {
          edit[1](null);
          props.start(title, [{ op: OP_CONFIG, args: { module: "router", key: key, value: String(chosen) } }]);
        } }, "Save"),
        h("button", { type: "button", className: "sy-button sy-copy", onClick: function () { edit[1](null); } }, "Cancel"));
    }
    function amountEditor() {
      var cents = Number(spend.cents_per_day || 0);
      var typed = val[0].amount !== undefined ? val[0].amount : cents > 0 ? String(cents / 100) : "";
      var after = val[0].after || spend.after_key || "free";
      return h("div", { className: "sy-bar", "data-sy": "edit-amount" },
        field("At most $", h("input", { type: "text", inputMode: "decimal", size: 8, "data-sy": "edit-amount-value", value: typed,
          onChange: function (ev) { setVal("amount", valueOf(ev)); } })),
        h("span", null, " a day, then "),
        h("select", { "aria-label": "After the limit", "data-sy": "edit-amount-after", value: after, onChange: function (ev) { setVal("after", valueOf(ev)); } },
          [["free", "stay on free models"], ["ask", "stop and ask me"]].map(function (o) { return h("option", { key: o[0], value: o[0] }, o[1]); })),
        h("button", { type: "button", className: "sy-button", "data-sy": "edit-amount-save", onClick: function () {
          var text = String(typed).trim().replace(/^\$/, "");
          if (!DOLLARS.test(text)) { setVal("error", "Enter an amount in dollars, like 5 or 2.50."); return; }
          var c = Math.round(parseFloat(text) * 100);
          if (c > 10000000) { setVal("error", "The limit can be at most $100000 a day."); return; }
          edit[1](null);
          props.start(c > 0 ? "Set the daily spending limit" : "Turn off the daily limit on paid models", setSpending(c, after, spend.paid_granted));
        } }, "Save"),
        h("button", { type: "button", className: "sy-button sy-copy", onClick: function () { edit[1](null); } }, "Cancel"),
        val[0].error ? h("p", { role: "alert", className: "sy-error" }, val[0].error) : null);
    }
    function addRule(which) {
      menu[1](false);
      if (which === "quota") { if (quota.on) note[1]("The quota rule is already on."); else rulesSet(true, fail.on); }
      if (which === "failure") { if (fail.on) note[1]("The failure rule is already on."); else rulesSet(quota.on, true); }
      if (which === "deep") { if (deep.on) note[1]("The deep work rule is already on."); else props.go("subagents"); }
      if (which === "spending") { if (spend.on) note[1]("The spending rule is already on."); else open("amount"); }
    }
    var subscribed = quota.wait_seconds !== undefined;
    var after = spend.after_key === "ask";
    var parts = { q: quota.parts || {}, d: deep.parts || {}, f: fail.parts || {}, s: spend.parts || {} };
    return h("div", { "data-sy": "rules-tab" },
      h("ol", { className: "sy-rules" },
        h("li", { className: "sy-rule", "data-sy": "rule-quota" },
          sw("quota", quota.on, "Quota rule", function () { rulesSet(!quota.on, fail.on); }),
          h("div", null,
            h("p", { className: "sy-rule-text" }, "When ", h(Pick, { marker: "pick-quota-model", text: parts.q.model || "my primary", onClick: function () { props.go("models"); } }),
              " runs out of quota, use ", h(Pick, { marker: "pick-quota-fallback", text: parts.q.fallback || "the best free model in my list", onClick: function () { props.go("models"); } }),
              " until the quota resets, then go back.",
              subscribed ? [" A subscription that reports its limit is left alone for ",
                h(Pick, { key: "w", marker: "pick-quota-wait", text: String(parts.q.wait || ""), onClick: function () { open("wait"); } }), "."] : null),
            edit[0] === "wait" ? seconds("wait", WAITS, quota.wait_seconds, "subscription_wait_seconds", "Change how long a subscription is left alone") : null,
            lines(quota),
            quota.blocked_by && primary && !subscribed ? h("div", null,
              h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "quota-offer", "aria-expanded": quotaFor[0] ? "true" : "false",
                onClick: function () { quotaFor[1](!quotaFor[0]); } }, "Set a quota on your primary"),
              quotaFor[0] ? h(QuotaForm, { model: primary, start: props.start }) : null) : null)),
        h("li", { className: "sy-rule", "data-sy": "rule-deep" },
          sw("deep", deep.on, "Deep work rule", function () {}, "On while a Research subagent exists."),
          h("div", null,
            h("p", { className: "sy-rule-text" }, "When a task needs deep work (research, several passes, long reasoning), hand it to ",
              h(Pick, { marker: "pick-deep-subagent", text: parts.d.subagent || "the Research subagent", onClick: function () { props.go("subagents"); } }),
              parts.d.model ? [" on ", h(Pick, { key: "m", marker: "pick-deep-model", text: parts.d.model, onClick: function () { props.go("subagents"); } })] : null,
              ", then return to my primary."),
            h("p", { className: "sy-help", "data-sy": "deep-line" }, DEEP_LINE),
            lines(deep, true),
            deep.blocked_by ? h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "deep-add",
              onClick: function () { props.go("subagents"); } }, "Add the Research subagent") : null)),
        h("li", { className: "sy-rule", "data-sy": "rule-failure" },
          sw("failure", fail.on, "Failure rule", function () { rulesSet(quota.on, !fail.on); }),
          h("div", null,
            h("p", { className: "sy-rule-text" }, "When a model fails, try the next one in my list and leave the failed one alone for ",
              h(Pick, { marker: "pick-failure-wait", text: String(parts.f.cooldown || ""), onClick: function () { open("cooldown"); } }), "."),
            edit[0] === "cooldown" ? seconds("cooldown", COOLDOWNS, fail.seconds, "cooldown_seconds", "Change how long a failed model is left alone") : null,
            lines(fail))),
        h("li", { className: "sy-rule", "data-sy": "rule-spending" },
          spend.on === null || spend.on === undefined ? h("span", { className: "sy-switch sy-switch-unknown" }, "Unknown") :
            sw("spending", spend.on, "Spending rule", function () {
              if (spend.on) props.start("Turn off the daily limit on paid models", setSpending(0, spend.after_key || "free", spend.paid_granted));
              else open("amount");
            }),
          h("div", null,
            spend.on === null || spend.on === undefined ? null : h("p", { className: "sy-rule-text" }, "Spend at most ",
              h(Pick, { marker: "pick-spend-amount", text: (parts.s.amount || "an amount") + " a day", onClick: function () { open("amount"); } }),
              " on paid models. After that, ",
              h(Pick, { marker: "pick-spend-after", text: String(parts.s.after || "stay on free models"), onClick: function () { open("amount"); } }),
              after ? " (or stay on free models)." : " (or stop and ask me)."),
            parts.s.today ? h("p", { className: "sy-desc", "data-sy": "spend-today" }, parts.s.today + " spent today. Subscribed and free models never count.") : null,
            edit[0] === "amount" ? amountEditor() : null,
            lines(spend)))),
      h("div", { className: "sy-bar" },
        h("button", { type: "button", className: "sy-button", "data-sy": "add-rule", "aria-expanded": menu[0] ? "true" : "false",
          onClick: function () { menu[1](!menu[0]); note[1](""); } }, "Add a rule"),
        menu[0] ? h("span", { className: "sy-bar", role: "group", "aria-label": "Rules you can add" },
          [["quota", "Quota"], ["deep", "Deep work"], ["failure", "Failure"], ["spending", "Spending"]].map(function (r) {
            return h("button", { type: "button", key: r[0], className: "sy-button sy-copy", "data-sy": "add-rule-" + r[0],
              onClick: function () { addRule(r[0]); } }, r[1]);
          }), h("span", { className: "sy-desc" }, "Only these four rules are available for now.")) : null),
      note[0] ? h("p", { role: "status", className: "sy-desc", "data-sy": "rules-note" }, note[0]) : null);
  }

  // History (spec 7.5): switches and the changes made here, newest first, with Undo where it is allowed.
  var HISTORY_PERIODS = [["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"]];
  function HistoryTab(props) {
    var period = useState("24h");
    var st = useLoad("/models/history?period=" + period[0], props.tick);
    var ask = useState(null);
    var msg = useState("");
    var data = st.data || {};
    var rows = data.rows || [];
    return h("div", { "data-sy": "history-tab" },
      h("div", { className: "sy-bar", role: "group", "aria-label": "Period", "data-sy": "history-periods" },
        HISTORY_PERIODS.map(function (p) {
          return h("button", { type: "button", key: p[0], className: "sy-button", "data-sy": "history-" + p[0],
            "aria-pressed": period[0] === p[0] ? "true" : "false", onClick: function () { period[1](p[0]); msg[1](""); } }, p[1]);
        })),
      (data.notes || []).map(function (n, i) { return h("p", { key: i, role: "status", className: "sy-help" }, String(n)); }),
      msg[0] ? h("p", { role: "status", className: "sy-desc", "data-sy": "history-msg" }, msg[0]) : null,
      st.loading && !st.data ? h(Status, { text: "Loading history" }) :
        st.error && !st.data ? h("p", { role: "alert", className: "sy-error" }, "History can't be shown right now.") :
          !rows.length ? h("p", { className: "sy-empty" }, "Nothing happened in this period.") :
            h("table", { className: "sy-table" },
              h("caption", { className: "sy-caption" }, "Newest first"),
              h("thead", null, h("tr", null, ["When", "What", "Why", "How long", ""].map(function (c, i) { return h("th", { scope: "col", key: i }, c); }))),
              h("tbody", null, rows.map(function (r, i) {
                return h("tr", { key: i, "data-sy": "history-row-" + i },
                  h("td", { className: "sy-nowrap" }, String(r.when || "")),
                  h("td", null, String(r.what || "")),
                  h("td", null, String(r.why || "")),
                  h("td", null, String(r.lasted || "")),
                  h("td", null, r.undo_id ? h("button", { type: "button", className: "sy-button sy-copy", "data-sy": "history-undo-" + i,
                    "aria-label": "Undo: " + String(r.what || ""), onClick: function () {
                      ask[1]({ id: r.undo_id, title: "Undo", label: "Undo", text: String(r.what || "") });
                    } }, "Undo") : null));
              }))),
      h(Confirm, { ask: ask[0], onCancel: function () { ask[1](null); }, onConfirm: function () {
        var a = ask[0];
        ask[1](null);
        if (!a) return;
        undoOne(a.id).then(function () { msg[1]("Undone."); props.refresh(); },
          function (e) { msg[1](plainError(e, "That change couldn't be undone.")); });
      } }));
  }

  // Settings (spec 7.6): Instances and projects come with plan 2.
  function SettingsTab() {
    return h("div", { "data-sy": "settings-tab" }, h("p", { className: "sy-empty", "data-sy": "settings-later" }, LATER));
  }
  // --- end models area ---

  // --- Page ------------------------------------------------------------------------------------------------
  var VIEWS = [["models", "Models", ModelsArea], ["modules", "Modules", Modules], ["inbox", "Inbox", Inbox],
    ["reports", "Reports", Report], ["core", "Signalbox core", CoreScreen]];
  var MODULE_ID = /^[a-z][a-z0-9_]{1,31}$/;

  // The host gives a plugin one route and no parameters, so a screen is named in the address's fragment:
  // #module=<id>, #core or #models (bookmarkable). Anything else opens the module list.
  function fromAddress() {
    var hash = window.location && typeof window.location.hash === "string" ? window.location.hash : "";
    var m = /^#module=(.*)$/.exec(hash);
    if (m && MODULE_ID.test(m[1])) return { view: "modules", module: m[1] };
    if (hash === "#core") return { view: "core", module: null };
    if (hash === "#models") return { view: "models", module: null };
    return { view: "modules", module: null };
  }

  // Replace the address, never push: the host's router owns history entries (and its state is kept).
  function setAddress(fragment) {
    var hist = window.history, loc = window.location;
    if (!hist || typeof hist.replaceState !== "function" || !loc) return;
    hist.replaceState(hist.state, "", (loc.pathname || "") + (loc.search || "") + fragment);
  }

  function Page() {
    var start = fromAddress();
    var view = useState(start.view);
    var tick = useState(0);
    var sync = useState({ loading: true, at: null });
    var count = useLoad("/inbox?state=open", tick[0]);
    var opened = useState(start.module); // H6 WP3: the module whose screen is open, or null for the list
    function reload() { sync[1]({ loading: true, at: sync[0].at }); tick[1](tick[0] + 1); }
    function settled() { sync[1]({ loading: false, at: Date.now() }); }
    function open(id) { opened[1](id); setAddress("#module=" + id); }
    function back() { opened[1](null); setAddress(""); }
    var open_ = (count.data && count.data.open) || 0;
    var at = sync[0].at ? new Date(sync[0].at) : null;
    var current = VIEWS.filter(function (v) { return v[0] === view[0]; })[0] || VIEWS[0];
    var shared = { tick: tick[0], refresh: reload, settled: settled };
    var panel = current[0] === "modules" && opened[0] ?
      h(ModuleScreen, Object.assign({ id: opened[0], back: back }, shared)) :
      h(current[2], Object.assign({ open: open }, shared));
    return h("main", { className: "sy-root" },
      h("h1", null, "Signalbox"),
      h("details", { className: "sy-intro", "data-sy": "intro" },
        h("summary", null, "What is this page?"),
        h("p", null, "Signalbox adds optional modules to Hermes: small add-ons that route requests, track usage, watch for problems and more. " +
          "Each module can do only what you have permitted."),
        h("ul", null,
          h("li", null, h("strong", null, "Models"), ": which model is in use and why, your list of models, your subagents, " +
            "when to switch, and what changed. Everything there is done on the page."),
          h("li", null, h("strong", null, "Modules"), ": what is installed, whether it is running, and what it still needs. ",
            h("strong", null, "Details"), " opens one module: its settings, what it can do, its status and its panels."),
          h("li", null, h("strong", null, "Inbox"), ": notices that need a person."),
          h("li", null, h("strong", null, "Reports"), ": read-only summaries of health, usage, security and recent changes."),
          h("li", null, h("strong", null, "Signalbox core"), ": Signalbox itself: its settings, the audit chain, where it runs, its newest records.")),
        h("p", null, "Outside the Models area, permissions, installs, updates, removal and settings are done from a terminal with the ", h("code", null, PROG),
          " command, never from this page. Each screen shows the exact command to copy.")),
      h("div", { role: "tablist", "aria-label": "Signalbox views", className: "sy-tabs", "data-sy": "tabs" },
        VIEWS.map(function (v) {
          var label = v[1] + (v[0] === "inbox" && open_ ? " (" + (open_ >= 200 ? "200+" : open_) + " open)" : "");
          return h("button", { type: "button", role: "tab", key: v[0], id: "sy-tab-" + v[0], "data-sy": "tab-" + v[0],
            "aria-selected": view[0] === v[0] ? "true" : "false", "aria-controls": "sy-panel",
            onClick: function () {
              view[1](v[0]); opened[1](null); setAddress(v[0] === "core" ? "#core" : v[0] === "models" ? "#models" : "");
            } }, label);
        })),
      h("div", { role: "toolbar", "aria-label": "Page actions", className: "sy-bar" },
        h("button", { type: "button", className: "sy-button", "data-sy": "refresh",
          "aria-disabled": sync[0].loading ? "true" : "false",
          onClick: function () { if (!sync[0].loading) reload(); } }, sync[0].loading ? "Refreshing\u2026" : "Refresh"),
        h("span", { role: "status", "aria-live": "polite", className: "sy-desc", "data-sy": "updated" },
          at ? "Updated " + pad(at.getHours()) + ":" + pad(at.getMinutes()) + ":" + pad(at.getSeconds()) : "")),
      h("div", { role: "tabpanel", id: "sy-panel", "aria-labelledby": "sy-tab-" + current[0] }, panel));
  }

  // The pure decisions and the views, for the tests that run this file under Node.
  window.__SIGNALBOX_VIEW__ = {
    safeUrl: safeUrl, hostOf: hostOf, rowModel: rowModel, sourceLinks: sourceLinks, formatWhen: formatWhen,
    failure: failure, fromAddress: fromAddress,
    addSubagent: addSubagent, changeSubagentModel: changeSubagentModel, setSpending: setSpending, makePrimary: makePrimary, replaceAndRemove: replaceAndRemove,
    plainText: plainText, findingText: findingText, quotaText: quotaText,
    ModelsArea: ModelsArea,
    Modules: Modules, Inbox: Inbox, Report: Report, Page: Page, ModuleScreen: ModuleScreen, CoreScreen: CoreScreen,
  };

  window.__HERMES_PLUGINS__.register("signalbox", Page);
})();
