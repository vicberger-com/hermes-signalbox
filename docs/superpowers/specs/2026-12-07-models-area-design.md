# Models area: design (piece 1 of 3)

Date: 2026-12-07. Status: approved by the operator, 2026-12-07. Brainstormed with the operator in the
signalbox-test session; mockups in `.superpowers/brainstorm/` (not committed).

## 1. Intent and why

Signalbox works, but it was written for someone who lives on the command line. The operator, and most people
who will use Hermes, configure applications by looking at them. Today the router's useful behaviour is
invisible (it switches models with no sign on screen), its controls are spread across two modules and a dozen
actions, and the dashboard answers "how do I change this?" with a command to copy.

The operator wants to sit down, see at a glance which model Hermes is using and why, change the primary in one
click, keep a short list of models they actually use, give subagents models suited to their jobs, and say in
plain sentences when Signalbox may switch. Every automatic switch must be visible when it happens.

This is the first of three pieces:

1. **Models area** (this design): the screen and the behaviour it needs, using signals the router has today.
2. **The sorter** (later): a small free model, with word rules as backup, labels each request quick, careful
   or deep with a one-line reason. Deep work is carried out by handing it to a research subagent.
3. **People and priority** (later): family members linked to names, a default kind of work per person,
   overrides ("priority", "take your time", "quick"), and what happens when everyone is on at once.
4. **Security and utility setting** (later, needs 3): one slider per person over a heat chart of concrete
   settings (where requests may go, who sorts them, paid spending, whether Signalbox may change Hermes's own
   settings, when Hermes asks before acting, outside tools, circuit breaker, model switches), single-cell
   overrides, a household floor nobody goes below, and "shared things follow the stricter person". The
   operator is about 70/30 security over utility; others in the household may choose differently.

Piece 1 must leave room for 2 to 4 without building them. Where piece 1 needs an answer piece 4 will later
make per person, it uses the operator's own position ("Careful", 70/30).

**The operator's providers.** A Claude subscription (flat price; its allowance is not readable, only "limit
reached"), a Hugging Face account and an OpenRouter pay-as-you-go key (both priced per use), and soon one or
more self-hosted instances, which will become the primary with everything else working as subagents.

## 2. Principle for the whole dashboard: the GUI is its own product

Decided by the operator; applies to this area now and to every other area later.

- The GUI covers the common work, roughly the half of the settings that covers 90% of what people do. It does
  not need to cover everything.
- **No command line appears anywhere in the GUI**: no commands to copy, no command names, no "run this in a
  terminal". When something is not in the GUI, the GUI says nothing about it.
- The command line stays complete and is documented in the reference docs, for people who choose it. The two
  are separate audiences, not one surface with a fallback.
- Each area puts the most important, most used information on its first tab; everything else goes in later
  tabs. Areas stay compact because the page also carries other parts of Signalbox.

## 3. Goals

- G1. A status strip, always visible at the top of the area: the model in use now, whether it is the primary,
  and when it is not, why (one plain sentence) with **Back now** and **Keep**.
- G2. One-click change of the primary.
- G3. A short list of at most 20 models the operator chose, each with a one-line "good at" label, its cost
  kind, its state today and a status light.
- G4. Subagents by job (for example Coding, Graphics, Research), each showing its model, changeable in one click.
- G5. Switching rules as plain sentences with on/off switches and clickable values (section 7).
- G6. A spending limit in **dollars per day** across paid models, with what happens after it is reached.
- G7. History of every switch: when, from what to what, and why, in plain words.
- G9. The operator decides, in Settings, the order and use of every instance (main, subagents only,
  fallback only, off), and any project can override that.
- G8. Every change made here is checked before it applies, shows what it will do, and can be undone (the
  existing change path, ADR-0019), without the operator seeing the word "command".

## 4. Non-goals (for piece 1)

- Judging the kind of work in a request (the sorter, piece 2). Piece 1's deep-work rule relies on Hermes's
  model handing research to the Research subagent (section 7, rule 2).
- People, per-person defaults and priority under load (piece 3).
- Redesigning the other modules' screens. They follow section 2 in later projects.
- Removing or shrinking the command line. Every existing command keeps working.
- Covering every router and registry setting in the GUI (size tiers, pool priorities, providers list,
  import diffs stay command-line or later-tab material).

## 5. Anti-goals (it fails even if it works)

- Any command text visible in the area, including in errors and empty states.
- A switch Signalbox made that the strip or History does not show.
- A list that grows back into a 100-model catalogue on the first tab.
- New paid work started after the daily dollar limit is reached, other than what section 7.4 rule 4 states
  as its known overshoot.
- A primary change that silently does not apply (for example a model the router cannot reach).

## 6. Constraints found in the code

- **Provider boundary.** The router changes only the request's `model`; it cannot change provider, base URL
  or key (router README, "Failover"). It routes only for providers in `[modules.router] providers`
  (default `["openrouter"]`). So within one conversation, switching and failover stay inside the provider
  that conversation uses. Reaching other providers is done with subagents (section 8, "Reaching several
  providers"), and a primary on another provider takes effect from the next conversation.
- **Prompt cache.** Hermes caches each conversation's prefix per model; switching model mid-conversation
  discards it and raises cost. Switches must be deliberate (rules), not per request churn, and History
  should make their cost visible where the meter can price it.
- **Cost kinds.** The registry knows `free`, `paid`, `self-hosted`. The operator also uses **subscribed**
  models (a plan with a quota, not a per-token bill). Subscribed is new: it counts against its quota, never
  against the dollar limit.
- **Money.** The meter estimates USD per response from models.dev prices (needs `fs.read`); unpriced models
  add nothing. The router's current paid control is a count of paid requests per day plus a per-consumer
  size rule, the `llm.paid` grant and `hard_stop`. The dollar limit replaces these four in the GUI.
- **Quotas.** The meter's quotas (`requests`, `tokens`, `cost_usd`; per day or month; scope one model, one
  provider or all) already make the router cool a scope down when used up. Rule 1 builds on this.
- **Subagents.** Worker roles (workers module) give each role a consumer `subagent:<role>` bound to a pool in
  the registry; the router routes the child's requests in that consumer. A role can instead be a persona
  (a Hermes profile with its own model). Hermes's model picks the role per task.
- **Change path.** Settings, grants and state-changing actions already go through check, then apply, with
  undo (ADR-0019); the dashboard backend proxies a fixed list of operations (ADR-0009) and refuses writes
  from other pages.
- **Dashboard build.** `dashboard/dist/index.js` and `style.css` are hand-written source with no build step,
  using only the Hermes plugin SDK and the plugin's own `/api/plugins/signalbox/` routes.
- **Hermes's own model setting.** Hermes has its own configured model per profile. Changing it applies to
  new sessions only (prompt-cache rule). The router can override it per request within its providers.

## 7. The screens

Layout B, chosen by the operator: a status strip, then four tabs (Models, Subagents, When to switch,
History), plus Settings last for projects and less-used options. Model names below are examples.

```
[●] Gemini 2.5 Flash   your primary · in use      ⤷ Research subagent working on Claude Sonnet 4.5 · 4 min
 Models | Subagents | When to switch | History
 ┌──────────────────────────────────────────────────────────────────────────────────────────┐
 │    Model                     Good at              Cost         Today                       │
 │ ●  Gemini 2.5 Flash [primary] general, fast        subscribed   62% of quota                │
 │ ●  Claude Sonnet 4.5          research, reasoning  subscribed   3 tasks       [Make primary]│
 │ ●  Qwen3 Coder                coding               free         idle          [Make primary]│
 │ ◐  DeepSeek V3                general backup       free         slow today    [Make primary]│
 │ ○  Llama 4 Maverick           long documents       free         failing, retry in 4 min     │
 │ ·  GPT-5 mini                 general              paid         off           [Turn on]     │
 │ 6 of 20 · Add a model                                                                       │
 └──────────────────────────────────────────────────────────────────────────────────────────┘
```

### 7.1 Status strip

- Shows the model the last main-conversation request went out on, a light, and one sentence.
- On the primary: "your primary · in use". Off it: what happened and why, from the decision that caused it
  ("Flash quota used up, on DeepSeek V3 (free) until 17:00", "research handed to the Research subagent",
  "Flash failing, on DeepSeek V3 for 1 min").
- **Back now** returns to the primary at the next request (clears the cool-down or override that caused the
  switch where one exists). **Keep** makes the current model stay until the operator says otherwise, shown as
  "kept by you".
- When the strip changes, it is visibly marked (colour) until looked at. No sound, no pop-up in piece 1.
- **Hand-offs are shown, not switched** (my call, from the builder check). A hand-off to a subagent does not
  change the main conversation's model, so the strip keeps the main model and adds a second line: "Research
  subagent working on Claude Sonnet 4.5 · 4 min". Back now and Keep do not apply to it: Hermes gives plugins
  no way to stop a child its model started, so the GUI offers nothing it cannot do. The line reads from the
  workers' record of running children; the main line reads from router decisions for `main`.

### 7.2 Models tab (first tab)

- The short list, at most 20 models the operator switched on. Columns: light, name (primary marked), good at,
  cost kind, today, one action.
- Lights: green working, amber slow or near quota, red failing or cooling down (with time to retry), grey off.
- **Today**: quota share for subscribed models, tasks or requests for others, cooling-down time when red.
- **Make primary** on any row; the current primary has none.
- Each row also shows its provider (Claude, Hugging Face, OpenRouter, self-hosted), because what a model can
  be used for depends on it (section 8).
- **Add a model** opens a picker over the catalogue the registry already imports, limited to providers the
  operator has set up in Hermes, searchable, showing provider, good-at, cost kind and context size. Adding a model
  switches it on and puts it on the list; the 21st is refused with "the list holds 20; remove one first".
- Row menu: change the good-at label, set cost kind (free, subscribed, paid), set a quota for a subscribed
  model, remove from the list.
- **Removing or turning off a model that is in use** (my call): refused with one sentence naming where it is
  used ("Gemini 2.5 Flash is your primary and the Coding subagent's model") and a picker to choose the
  replacement for each use in the same change, so the check and Undo cover all of it. A model a catalogue
  import marks as no longer listed by its source stays on the list with an amber light and "no longer
  offered by <provider>".
- **Good at** is one short phrase per model. Proposed default: filled from catalogue tags where possible
  (for example tools, vision, reasoning), always editable; the operator's text wins.

### 7.3 Subagents tab

- One row per worker role: job name, its model (or "uses the profile <name>" for a persona), cost kind,
  **Change**. Change offers the short list only.
- **Add a subagent**: name, what it is for (one sentence, which Hermes's model sees when choosing a role), its
  model from the short list, on any provider. Under the hood: a model on the main conversation's provider is
  a worker role with a pool of one model bound to `subagent:<role>`; a model on another provider is a
  persona role running as a Hermes profile on that provider. The operator never sees pools, consumers or
  profiles. Example set for the operator: Research on the Claude subscription, Graphics on Hugging Face,
  Coding on a free OpenRouter model.
- A Research subagent is offered by default because rule 2 depends on it.

### 7.4 When to switch tab

Four rules, each a sentence with an on/off switch and clickable values. Each shows when it last acted.

1. **Quota.** "When *my primary* runs out of quota, use *the best free model in my list* until the quota
   resets, then go back." For a per-use model this uses a meter quota (the rule offers to set one if none
   exists). For a subscription, whose allowance Signalbox cannot read, "runs out" means the provider answered
   "limit reached"; the model is set aside and retried after a wait the operator sets (default 1 hour), and the
   rule says it cannot predict the reset. The fallback must be on the same provider as the conversation; if
   none is listed, the rule says so.
2. **Deep work.** "When a task needs deep work (research, several passes, long reasoning), hand it to *the
   Research subagent* on *Claude Sonnet 4.5*, then return to my primary." In piece 1 Hermes's model decides
   when to hand off (the role's one-sentence purpose tells it when); the line under the rule says "Hermes
   decides when to hand research off; Signalbox will decide from piece 2". The main conversation never
   changes model, so its cache survives.
3. **Failure.** "When a model fails, try the next one in my list and leave the failed one alone for *1
   minute*." (Today's failover and `cooldown_seconds`.)
4. **Spending.** "Spend at most *$5 a day* on paid models. After that, *stay on free models* (or *stop and
   ask me*)." Shows today's spend. "Stop and ask me" blocks the turn with a plain message, as `hard_stop`
   does today. Subscribed and free models never count. Setting a limit above $0 is the operator's consent to
   paid use; the GUI must not also ask for a separate permission.
   My calls from the builder check, shown to the operator in the rule's help text in plain words:
   - The limit covers all paid spend of the day, main conversation and subagents together.
   - It is a stop for new paid work, not a meter that can refuse a request in flight: the meter prices a
     response after it returns, so requests already running when the limit is reached finish and may take
     the day slightly over. The rule shows the actual spend, including any overshoot.
   - A paid model with no known price cannot be added to the list as paid until the operator enters a price
     per million tokens (the picker asks); otherwise its spend would be invisible.
   - "Stop and ask me" blocks new main-conversation turns. Subagents cannot be blocked by Signalbox, so after
     the limit they are steered to free models, as with "stay on free models".

**Add a rule** is shown but offers only these four in piece 1 (time of day, per subagent and cost reached are
for later). Rules may be switched off; an off rule leaves the router's current behaviour for that case.

### 7.5 History tab

- Newest first: time, from → to, why (the same sentence the strip showed), how long it lasted, and its cost
  where the meter priced it (the cost: plan 2; plan 1's History has no cost column).
- Filters: today, 7 days, 30 days.
- Every change the operator made in this area also appears, with **Undo** where the change path allows it.

### 7.6 Settings tab (last tab)

**Instances.** Every place a model can run, one row each, named by the operator: for example "Self-hosted
(office server)", "Self-hosted (GPU box)", "Claude subscription", "Hugging Face", "OpenRouter". Each row:

- **Order**: dragged into rank. This is the priority Signalbox follows whenever it picks or falls back:
  which instance's model becomes primary when the current one is unavailable, and which instance a new
  subagent is offered first.
- **Use**: one of *main conversation*, *subagents only*, *fallback only*, *off*.
- **Who may use it**: *everyone* for now; per person once piece 3 exists (the control is shown disabled with
  "comes with people" until then, or hidden; builder's call).
- Its light and one line of state (reachable, limit reached, not set up in Hermes).

An instance Hermes is not set up for (no key, no endpoint) is shown with "not set up" and cannot be given a
use; setting up keys and endpoints stays outside this area in piece 1.

**Projects.** A list of named projects, plus **Default**. Each project shows only what it changes from
Default: instance order, instance use, primary, subagents, rules on or off. **Use this project** makes new
conversations use it; the strip names the active project. Editing a project is the same screen as Default
with "changed from Default" marked on each altered row and a **Reset to Default** per row.

**Precedence**: a project's setting wins over Default; within either, the primary must be a model on an
instance whose use is *main conversation*, and the GUI refuses (with one sentence) a combination that leaves
no main instance.

## 8. Approaches considered

**Layout.** A, everything on one page; B, a status strip plus tabs. The operator chose **B**: cleaner, more
concise, and it follows "most used first, the rest in later tabs", which matters because the page carries
other areas too.

**How Signalbox tells the kind of work** (decided now, built in piece 2): A, word and signal rules; B, a small
free sorter model with a one-line reason; C, let Hermes's model hand deep work to a subagent. The operator
chose **B with A as backup**, with deep work carried out the C way. Piece 1 uses C alone, which needs no new
judgment and leaves the main conversation's cache intact.

**Reaching several providers.** A, subagents per provider: the main conversation stays on one provider, and
each subagent runs on the provider of its model. B, a local gateway in front of every provider, so the router
can switch anything at any time (another component holding every key; unclear whether a Claude subscription
can be reached through one). C, extend Signalbox to change provider per request (unverified against Hermes,
and reverses the bridge's model-only rule). The operator chose **A, configurable**: it matches the plan of a
self-hosted main agent with everything else as workers, needs no new component, and keeps each key with its
provider. B can be added later if switching provider mid-conversation turns out to matter.

**What "primary" means.** The model the main conversation runs on: a provider and a model. Changing it
within the conversation's provider applies at the next request (the router's pin). Changing it to another
provider applies from the next conversation, because Hermes binds a conversation to its provider; the GUI
says "from your next conversation" when that is the case. Both write Hermes's own model setting so Hermes and
Signalbox agree even when Signalbox is stopped. Earlier options considered: router pin only (applies at once
but only while Signalbox runs, and cannot cross providers) and Hermes's setting only (never applies to the
current conversation).

**Instances and projects are the operator's settings, not design decisions.** Which instance is main, the
order the others are tried in, and what each is used for are set by the operator in the Settings tab
(section 7.6). The operator's own default (self-hosted as main once it exists, everything else for
subagents) is just one way to fill those settings in. A **project** overrides any of them for that project,
for example "Claude subscription first for the main conversation in Book draft". How a project is stored is
plumbing the operator never sees: my call is a Hermes profile (profiles already carry their own model,
provider, skills and history, kept apart from each other), and choosing a project in the GUI means new
conversations use it. The builder must confirm how Hermes lets a running gateway or desktop app switch
profile.

**Writing Hermes's settings.** ADR-0005 lets Signalbox write exactly one Hermes setting, `skills.disabled`.
Setting the primary, creating persona subagents and creating projects need Hermes's model, provider and
profile settings too, so the allow-list must be widened. The operator decided this is a choice each person
makes on the security–utility setting (piece 4). Until piece 4 exists, piece 1 uses the operator's position:
**each such change is shown and needs confirming before it applies** ("This changes Hermes's model to Claude
Sonnet 4.5 from your next conversation. Apply?"), on top of the change path's check and undo. The widening
needs its own ADR, superseding ADR-0005's allow-list, with a fresh security review.

## 9. What has to change underneath (requirements, not a plan)

- A **dashboard area** for Models in the Signalbox tab (address `#models`), first among the areas, with the
  strip and four tabs. Hand-written JS and CSS as today.
- **Backend routes** in `plugin_api.py` for what the area reads and writes; writes go through
  `/change/check` and `/change/apply` with the existing guards.
- **Registry**: a "listed" flag (or equivalent) separating the short list from the catalogue; a per-model
  good-at text; the cost kind `subscribed`.
- **Router**: a dollar-per-day limit using the meter's cost estimates, replacing in the GUI the paid request
  count, the per-size rule and the separate grant (the command-line controls may stay); a "kept by you"
  override; a structured, plain-language reason on every decision that switched away from the primary, which
  the strip and History read.
- **Workers**: creating a role with one model from the GUI, hiding pool and binding; for a model on another
  provider, creating the persona's Hermes profile with that provider and model.
- **Instances**: a stored, ordered list of instances with a use each (main, subagents only, fallback only,
  off), read by the router for fallback order and by the GUI for what it offers. An instance maps to a
  Hermes provider (and, for self-hosted, its endpoint).
- **Projects**: overrides of Default (instance order and use, primary, subagents, rules), stored as a
  Hermes profile, chosen from Settings.
- **Hermes settings writes**: a new ADR widening ADR-0005's allow-list to model, provider and profile
  creation, each write confirmed by the operator before it applies (section 8), with a security review.
- **Readiness**: anything that stops a rule from working (no quota on the primary, meter not running, no
  prices, primary not reachable) is shown on that rule in words, never as a missing grant name.
- **Permissions**: the GUI never asks the operator to grant capabilities by name. Turning a rule on that needs
  a capability grants it through the change path as part of that change, shown in the check result in plain
  words ("lets the router use paid models, up to $5 a day").

- **Existing installs** (my call): nothing is rewritten on upgrade. The Spending rule starts from what is in
  effect: if paid use is currently impossible (no grant, no rule or a budget of 0) it shows off with $0;
  otherwise it shows on, with today's spend and an empty amount the operator must fill in before it applies.
  Once the operator sets a dollar amount here, it is the limit; an old paid-request count set from the
  command line still applies as an extra ceiling, and the rule's help text says so in words.

## 10. Trust but validate (ADR-0016)

Each function in the area has its own way to see it was done and done right:

| Function | Done | Done right | Correct it |
|---|---|---|---|
| Make primary | strip and list show it | next request in History went out on it | Undo, or Make primary again |
| Quota rule | History row "quota used up" | it went back after reset (History) | switch off, change model |
| Deep-work rule | History row naming the Research subagent | cost of the handed-off part shown | change the subagent's model |
| Spending limit | today's spend on the rule | spend never above the limit unless "keep going" | change the amount |
| Failure rule | red light with retry time | History shows the fallback | change the minutes |

## 11. Left to the builder

- Exact API shapes, storage of the listed flag and good-at text, and how "kept by you" is stored.
- Wording of each plain sentence (keep the operator's tone: short, no jargon, no command names).
- How the dollar limit is enforced across concurrent requests (the router already charges under one lock).
- How the area behaves when a module it needs is stopped (each tab says what is missing in words and how to
  start it from the GUI).
- Accessibility: lights also carry a word, everything works by keyboard.

## 12. Open for the operator

The builder check's two questions are answered (providers and quota windows: section 1 and rule 1; writing
Hermes's settings: section 8). Still open, smaller:

- Whether the strip's colour marker for a new switch is enough, or a desktop notification is wanted later.
