"use strict";
const assert = require("node:assert/strict");
const net = require("node:net");
const { once } = require("node:events");
const test = require("node:test");

const { Wifi } = require("../src/wifi");

const ID = "01234567-89ab-cdef-0123-456789abcdef";
const BSSID = "02:00:00:00:12:ab";
const text = (packed) => Buffer.from(packed, "base64").toString("utf8");

function pretend({ connected = true, answers = {}, port, open = () => null, orders = [] } = {}) {
  const ran = [];
  const posted = [];
  const settings = { values: {}, save(more) { Object.assign(this.values, more); } };
  const wifi = new Wifi({
    port,
    log() {},
    settings,
    door: {
      open,
      async getJson() {
        if (orders.length === 1) wifi.running = false;
        return orders.shift();
      },
      async postJson(path, body) { posted.push([path, body]); },
    },
    async run(words) {
      const [, action, ...more] = words;
      ran.push([action, ...more]);
      const adapter = { id: ID, connected, profile: connected ? "Home & more" : null, ssid: connected ? "Home" : null };
      const usual = { status: { adapter }, scan: { adapter, networks: [] }, join: { address: "127.0.0.1", camera: "127.0.0.1" }, leave: {} };
      return { code: 0, stdout: JSON.stringify(answers[action]?.() ?? usual[action]) };
    },
  });
  return { wifi, ran, posted, settings };
}

test("scans for the engine and tells the PC's own network", async () => {
  const { wifi, ran, posted } = pretend({ orders: [{ id: 0, order: null }, { id: 5, order: { do: "scan", name: "Böse \"Katze\"", times: 3 } }] });
  await wifi.start();
  assert.equal(text(ran[0][4]), "Böse \"Katze\"");
  assert.deepEqual(posted, [["/api/wifi/done", { id: 5, result: { networks: [], own: "Home" } }]]);
});

test("says in words what is wrong, and refuses other orders", async () => {
  const { wifi, posted } = pretend({
    answers: { scan: () => ({ problem: "no-adapter", detail: "no-adapter" }) },
    orders: [{ id: 1, order: { do: "scan" } }, { id: 2, order: { do: "constructor" } }],
  });
  await wifi.start();
  assert.match(posted[0][1].problem, /Plug in a USB Wi-Fi adapter/);
  assert.match(posted[1][1].problem, /could not use/);
});

test("goes back to the PC's own network, once", async () => {
  const { wifi, ran, settings } = pretend();
  await wifi.join({ name: "Tapo_Cam_12AB", bssid: BSSID });
  assert.equal(wifi.busy, true);
  await Promise.all([wifi.leave(), wifi.leave()]);
  await wifi.leave();
  assert.deepEqual(ran.map(([action]) => action), ["status", "join", "leave"]);
  assert.equal(text(ran[2][4]), "Home & more");
  assert.equal(settings.values.wifiBorrowed, null);
});

test("goes back if the camera's network could not be joined", async () => {
  const { wifi, ran } = pretend({ connected: false, answers: { join: () => ({ problem: "join" }) } });
  await assert.rejects(wifi.join({ name: "Tapo_Cam_12AB", bssid: BSSID }));
  assert.deepEqual(ran.at(-1), ["leave", "-Adapter", ID]);
  assert.equal(wifi.busy, false);
});

test("goes back after the app or the PC stopped halfway", async () => {
  const { wifi, ran, settings } = pretend({ orders: [{ id: 0, order: null }] });
  settings.save({ wifiBorrowed: { id: ID, profile: "Home" } });
  await wifi.start();
  assert.equal(ran[0][0], "leave");
  assert.equal(wifi.busy, false);
});

test("stops trying after a while", async () => {
  const { wifi, ran, settings } = pretend({ answers: { leave: () => ({ problem: "back" }) } });
  settings.save({ wifiBorrowed: { id: ID, profile: "Home" } });
  await assert.rejects(wifi.leave());
  assert.equal(ran.length, 3);
  assert.equal(wifi.busy, false);
});

test("passes what the engine sends on to the camera", async (t) => {
  const camera = net.createServer((socket) => socket.on("data", (data) => socket.end(`camera got ${data}`))).listen(0, "127.0.0.1");
  const engine = net.createServer().listen(0, "127.0.0.1");
  await Promise.all([once(camera, "listening"), once(engine, "listening")]);
  t.after(() => { camera.close(); engine.close(); });
  const waiting = [];
  engine.on("connection", (socket) => waiting.push(socket));
  const { wifi } = pretend({
    port: camera.address().port,
    open: (place) => { assert.equal(place, "camera"); return net.connect(engine.address().port, "127.0.0.1"); },
  });
  await wifi.join({ name: "Tapo_Cam_12AB", bssid: BSSID });
  while (waiting.length < 3) await once(engine, "connection");
  // More than the app keeps ready, one after the other.
  for (let i = 0; i < 5; i++) {
    while (waiting.length <= i) await once(engine, "connection");
    waiting[i].write(`hello ${i}`);
    const [said] = await once(waiting[i], "data");
    assert.equal(String(said), `camera got hello ${i}`);
  }
  await wifi.leave();
  assert.ok([...wifi.waiting].every((socket) => socket.destroyed));
  for (const socket of waiting) socket.destroy();
});
