"use strict";
// The settings page. An input's name says what it is in harbor.toml: "menu.price", or "screens.1.address". harbor/settings.py writes the file.
const $ = id => document.getElementById(id);
const form = $("form"), inputs = () => [...form.elements].filter(e => e.name);
// One row per setting of a screen: its name in harbor.toml, its label, what it means
const ROWS = [
  ["name", "Name", ""],
  ["monitor", "Monitor", "Where harbor opens this screen's menu"],
  ["menu_channel", "Menu channel", "The TV's channel with this menu. 0 = not set"],
  ["menu_program", "Menu program", "Only for a digital channel. 0 = analog"],
  ["gamecube_slot", "GameCube", "Which one of the unit"],
  ["gamecube_channel", "GameCube channel", "The TV's channel with this GameCube, always analog. 0 = not set"],
  ["address", "TV address", "The TV's own number on the coax. 0 = not set"],
  ["terminal", "TV number", "The key server's name for the TV: 1 to 120, a different one for each"],
  ["key_port", "Key server output", "The one that goes to the GameCube unit, the same for all screens"]];
let state = null, loaded = {}, live = null, message = "", loading = false;

const read = i => i.type === "checkbox" ? i.checked : i.type === "number" || i.dataset.number ? i.value === "" ? null : Number(i.value) : i.value;
const write = (i, value) => { if (i.type === "checkbox") i.checked = value; else i.value = value; };
const changed = () => inputs().filter(i => i.name in loaded && read(i) !== loaded[i.name]);

function element(tag, properties = {}, ...children) {
  const e = Object.assign(document.createElement(tag), properties);
  e.append(...children);
  return e;
}

function field(key, label, screen, number) {
  const name = `screens.${number}.${key}`, ariaLabel = `${label} of ${screen.name}`;
  if (key === "name") return element("input", {name, ariaLabel, type: "text", maxLength: 40, required: true});
  if (key !== "monitor" && key !== "gamecube_slot") return element("input", {name, ariaLabel, type: "number"});
  const select = element("select", {name, ariaLabel}), options = key === "gamecube_slot" ? [0, 1, 2, 3].map(n => [n, "GameCube " + n]) :
    Array.from({length: Math.max(state.monitors.length, Object.keys(state.values.screens).length, screen.monitor)}, (_, i) => {
      const size = state.monitors[i];
      return [i + 1, `${i + 1}${i ? "" : ", the leftmost"}${size ? `, ${size[0]} × ${size[1]}` : state.monitors.length ? ", not connected" : ""}`];
    });
  if (!options.some(([n]) => n === screen[key])) options.unshift([screen[key], String(screen[key])]);
  select.append(...options.map(([n, t]) => new Option(t, n)));
  select.dataset.number = "1";
  return select;
}

function build() {
  const screens = Object.entries(state.values.screens);
  $("tvs").tHead.replaceChildren(element("tr", {}, element("th"), ...screens.map(([n]) => element("th", {textContent: "Screen " + n})), element("th")));
  $("tvs").tBodies[0].replaceChildren(...ROWS.map(([key, label, hint]) => element("tr", {}, element("th", {scope: "row", textContent: label}),
    ...screens.map(([n, s]) => element("td", {}, field(key, label, s, n))), element("td", {className: "hint", textContent: hint}))));
  for (const i of inputs()) if (i.type === "number") {
    [i.min, i.max] = state.ranges[i.name.split(".").pop()];
    i.required = true;
  }
}

async function load() {
  loading = true;
  const before = state && Object.keys(state.values.screens).length, dirty = new Set(changed().map(i => i.name));
  state = await (await fetch("/api/settings")).json();
  loading = false;
  if (Object.keys(state.values.screens).length !== before) build();
  for (const i of inputs()) {
    const [part, ...rest] = i.name.split("."), value = rest.reduce((v, key) => v[key], state.values[part]);
    if (!dirty.has(i.name)) write(i, value);        // what was typed and not saved yet stays
    loaded[i.name] = value;
  }
  draw();
}

function drawFound() {
  const screens = Object.keys(state.values.screens), used = screens.map(n => read(form.elements[`screens.${n}.address`]));
  const free = state.found.filter(a => !used.includes(a));
  $("found").replaceChildren(...free.flatMap(a => [`The key server found a TV with the address ${a}. `, ...screens.map(n => {
    const b = element("button", {type: "button", className: "plain small", textContent: "Use for " + state.values.screens[n].name});
    b.addEventListener("click", () => { write(form.elements[`screens.${n}.address`], a); draw(); });
    return b;
  }), element("br")]), free.length ? "" : element("span", {}, "To find a TV's address and try its channels, use the ",
    element("a", {href: "/keyserver", textContent: "key server test"}), "."));
}

function draw() {
  if (!state) return;
  const all = changed(), n = all.length, s = live || state, name = i => form.elements[i];
  for (const i of inputs()) i.classList.toggle("changed", all.includes(i));
  $("fields").disabled = !!s.problem;
  $("problem").hidden = !s.problem;
  $("problem").textContent = `There is a mistake in the file, so harbor goes on with the settings from before. Correct it in an editor: ${s.problem}`;
  $("demo").hidden = !state.demo;
  const minutes = name("menu.play_minutes").value;
  $("offer").textContent = `${name("menu.play_time").value.replaceAll("{minutes}", minutes)} ${name("menu.price").value}`.trim() || "Nothing";
  drawFound();
  $("save").disabled = $("undo").disabled = !n || !!s.problem;
  $("message").className = message ? "bad" : "";
  $("message").textContent = message || (n ? `${n} ${n === 1 ? "change" : "changes"}, not saved yet`
    : s.waiting.length ? `Saved. The TVs and connections change when ${s.waiting.join(" and ")} ${s.waiting.length > 1 ? "have" : "has"} ended.`
    : s.restart.length ? `Saved. Start harbor again to change ${s.restart.join(" and ")}.` : "Everything is saved and in use.");
}

// harbor's messages use the names in harbor.toml: put the labels of this page there, and go to the field
function explain(error) {
  const of = key => [...changed(), ...inputs()].find(i => i.name.endsWith("." + key));
  let first = null;
  const words = error.replace("harbor.toml: ", "").replace(/(same )?\b([a-z]+(?:_[a-z]+)*)\b/g, (all, same = "", key) => {
    const input = (same || key.includes("_")) && of(key);
    if (!input) return all;
    first = first || input;
    const row = ROWS.find(r => r[0] === key);
    return `${same}"${row ? row[1] : form.querySelector(`label[for=${input.id}]`).textContent}"`;
  });
  if (first) first.focus();
  return words[0].toUpperCase() + words.slice(1) + (/[.?!]$/.test(words) ? "" : ".");
}

form.addEventListener("submit", async e => {
  e.preventDefault();
  const wanted = {};
  for (const i of changed()) {
    const path = i.name.split("."), key = path.pop();
    path.reduce((o, part) => o[part] = o[part] || {}, wanted)[key] = read(i);
  }
  $("save").disabled = true;
  $("message").textContent = "Saving …";
  try {
    const r = await fetch("/api/settings", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(wanted)});
    if (r.ok) {
      message = "";
      for (const i of changed()) loaded[i.name] = read(i);
      await load();
    } else message = explain((await r.json()).error);
  } catch { message = "harbor doesn't answer. Nothing was saved."; }
  draw();
});
form.addEventListener("input", () => { message = ""; draw(); });
$("undo").addEventListener("click", () => {
  for (const i of changed()) write(i, loaded[i.name]);
  message = "";
  draw();
});
addEventListener("beforeunload", e => { if (changed().length) e.preventDefault(); });

new EventSource("/events").onmessage = async e => {
  const all = JSON.parse(e.data);
  live = all.settings;
  $("gamecube").textContent = all.gamecube;
  $("keyserver").textContent = all.keyserver;
  if (loading) return;
  if (!state || state.version !== live.version || state.run !== all.run) { await load(); state.run = all.run; }
  draw();
};
