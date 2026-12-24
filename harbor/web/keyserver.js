"use strict";
// The key server test page. harbor/kstest.py does the work; this page asks it for its state twice a second.
const $ = id => document.getElementById(id);
let state = null, step = -1, from = 0, order = [], rows = "";

async function ask(message) {
  const r = await fetch("/api/keyserver", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(message)});
  const error = r.ok ? "" : (await r.json()).error;
  $("error").textContent = error && error[0].toUpperCase() + error.slice(1) + ".";
  $("error").hidden = !error;
  await update();
  return !error;
}

function element(tag, text = "", className = "") {
  return Object.assign(document.createElement(tag), {textContent: text, className});
}

function row(...cells) {
  const tr = document.createElement("tr");
  tr.append(...cells.map(c => { const td = document.createElement("td"); td.append(c); return td; }));
  return tr;
}

function button(text, message) {
  const b = element("button", text, "plain small");
  b.addEventListener("click", async () => {
    b.disabled = true;                      // a tune takes seconds
    await ask(typeof message === "function" ? message() : message);
    b.disabled = false;
  });
  return b;
}

const code = e => "0x" + e.code.toString(16).toUpperCase().padStart(2, "0");
const NAMES = {a: "A", b: "B", menu: "MENU", up: "up", down: "down", left: "left", right: "right"};

// ---- the tables with inputs are only built when something in them has changed, or the input would lose what was typed
function build() {
  const now = JSON.stringify([state.tvs.map(t => [t.name, t.address, t.tv]), state.found]);
  if (now === rows) return;
  rows = now;
  $("tvs").replaceChildren(...state.tvs.map(t => row(t.name, t.address ? String(t.address) : "not set", t.tv || "–",
    t.address ? button("Ask again", {do: "status", terminal: t.terminal}) : "")));
  const free = state.found.filter(a => !state.tvs.some(t => t.address === a));
  $("found").replaceChildren(...(free.length ? free.flatMap(a => [element("span", `Found: ${a} `),
    ...state.tvs.map(t => button("Use for " + t.name, {do: "address", terminal: t.terminal, address: a})), document.createElement("br")])
    : [state.found.length ? "All TVs that were found are in use." : "No other TV was found so far."]));
  const old = [...$("tune").querySelectorAll("tr")].map(tr => [...tr.querySelectorAll("input,select")].map(i => i.value));
  $("tune").replaceChildren(...state.tvs.map((t, i) => {
    const channel = element("input"), program = element("input"), to = element("select");
    for (const [input, max, label] of [[channel, 255, "Channel"], [program, 65535, "Program"]])
      Object.assign(input, {type: "number", min: 0, max, ariaLabel: `${label} for ${t.name}`});
    to.ariaLabel = "Controller of " + t.name;
    to.append(new Option("the menu", ""), ...[0, 1, 2, 3].map(n => new Option("GameCube " + n, n)));
    const on = /channel (\d+)/.exec(t.tv);
    channel.value = t.menu_channel || (on ? on[1] : "");
    program.value = 0;
    if (old[i] && old[i][0]) [channel.value, program.value, to.value] = old[i];
    return row(t.name, channel, program, to, t.address ? button("Go", () => ({do: "tune", terminal: t.terminal, channel: Number(channel.value),
      program: Number(program.value), gamecube: to.value === "" ? null : Number(to.value)})) : "needs an address");
  }));
}

function draw() {
  $("status").textContent = `${state.host} port ${state.port}: ${state.status}`;
  $("network").replaceChildren(...state.network.map(([ok, text]) => element("li", text, ok ? "ok" : "bad")));
  $("network").hidden = !state.network.length;
  $("setup").hidden = state.driver;
  $("toggle").hidden = !state.driver;
  $("toggle").textContent = state.on ? "End the test" : "Start the test";
  $("onoff").textContent = !state.driver ? "" : state.on ? "The test is on: the screens don't react to keys until it ends or this page is closed."
    : "During the test the screens don't react to keys.";
  $("test").hidden = !state.on;
  if (!state.on) step = -1;
  if (!state.driver) return;
  build();
  $("tried").textContent = state.tried.join("\n");
  $("tried").hidden = !state.tried.length;
  $("keys").replaceChildren(...state.keys.slice().reverse().map(e => {
    const tv = state.tvs.find(t => t.terminal === e.terminal);
    return row(e.time, tv ? tv.name : "TV " + e.terminal, e.device, code(e) + (e.held ? " held" : ""), e.key ? NAMES[e.key] : "–");
  }));
  $("keep").hidden = !state.keep.length;
  $("lines").textContent = state.keep.map(([name, lines]) => `# ${name}\n${lines.join("\n")}`).join("\n\n");
  walk();
  $("buttons").replaceChildren(...order.map((name, i) => {
    const e = state.buttons[name], came = e && "code" in e;
    const tr = row(name, came ? code(e) : "", !e ? "" : !came ? "nothing arrived" : e.key ? NAMES[e.key] : state.expected[name] ? "–" : "not used");
    tr.className = i === step ? "now" : !e || e.right && !state.expected[name] ? "" : e.right ? "ok" : "bad";
    return tr;
  }));
}

// ---- the walk through the buttons
function walk() {
  order = Object.keys(state.expected);
  const last = state.keys.at(-1), next = state.keys.find(e => e.number > from && !e.held && e.source !== 255);
  if (step >= 0 && next && !walk.busy) {
    walk.busy = true;
    ask({do: "button", name: order[step], event: next.number}).then(() => {
      setTimeout(() => {                    // a stick or a button that is held sends more for a moment
        from = state.keys.at(-1).number;
        step = step + 1 < order.length ? step + 1 : -1;
        walk.busy = false;
        draw();
      }, 700);
    });
  }
  if (step < 0 && last) from = last.number;
  const tried = order.filter(n => n in state.buttons), wrong = tried.filter(n => !state.buttons[n].right);
  $("ask").textContent = step >= 0 ? walk.busy ? "Got it" : "Press " + order[step] : !tried.length ? "–"
    : wrong.length ? `${wrong.length} of ${tried.length} buttons are different from what harbor expects` : `All ${tried.length} buttons are right`;
  $("walk").textContent = step >= 0 ? "Stop" : tried.length ? "Start again" : "Start";
  $("skip").hidden = step < 0;
}

$("walk").addEventListener("click", () => { step = step >= 0 ? -1 : 0; draw(); });
$("skip").addEventListener("click", async () => {
  if (walk.busy) return;
  await ask({do: "button", name: order[step], event: null});
  step = step + 1 < order.length ? step + 1 : -1;
  draw();
});
$("toggle").addEventListener("click", async () => {
  const start = !state.on;
  if (await ask({do: start ? "start" : "stop"}) && start)
    for (const t of state.tvs) if (t.address) await ask({do: "status", terminal: t.terminal});
});
$("save").addEventListener("click", () => ask({do: "save"}));
document.querySelector("[data-do=network]").addEventListener("click", async e => {
  e.target.disabled = true;
  await ask({do: "network"});
  e.target.disabled = false;
});

async function update() {
  state = await (await fetch("/api/keyserver")).json();
  draw();
}
(async function loop() {
  try { await update(); } catch { $("status").textContent = "harbor doesn't answer."; }
  setTimeout(loop, 500);
})();
