"use strict";
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const test = require("node:test");

const { Alerts } = require("../src/alerts");
const { Link } = require("../src/link");

const settle = () => new Promise((resolve) => { setImmediate(() => setImmediate(resolve)); });

function start(t) {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: 1_800_000_000_000 });
  const children = [];
  const wsl = {
    stopped: 0,
    link() {
      const child = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough(), stderr: new PassThrough(), said: "" });
      child.stdin.on("data", (chunk) => { child.said += chunk; });
      child.kill = () => child.emit("close", null);
      children.push(child);
      return child;
    },
    async stop() { this.stopped += 1; },
    pipe: () => ({ stderr: new PassThrough() }),
  };
  const door = { place: null, up: true, alive: async () => door.up };
  const pc = { address: "192.168.1.20" };
  const pipes = [];
  const parts = {
    online: async () => pc.online,
    makePipe() {
      const pipe = Object.assign(new EventEmitter(), { close() { pipe.closed = true; } });
      pipes.push(pipe);
      return pipe;
    },
  };
  const link = new Link(wsl, door, () => ({ address: pc.address }), () => {}, parts);
  const events = [];
  for (const name of ["ready", "lost", "problem"]) link.on(name, () => events.push(name));
  link.start();
  return { children, wsl, door, pc, link, events, pipes };
}
const READY = '{"event":"ready","address":"172.20.0.2","port":18790,"key":"k"}\n';

test("tells the engine about the PC and remembers the way in", async (t) => {
  const { children, door, pc, link, events } = start(t);
  children[0].stdout.write(`noise\n${READY}`);
  await settle();
  assert.deepEqual(door.place, { address: "172.20.0.2", port: 18790, key: "k" });
  assert.deepEqual(events, ["ready"]);
  link.update(); // nothing changed
  pc.address = "192.168.1.21";
  link.update();
  await settle();
  const told = children[0].said.trim().split("\n").map(JSON.parse);
  assert.deepEqual(told.map(({ address }) => address), ["192.168.1.20", "192.168.1.21"]);
});

test("goes around a network that is blocked", async (t) => {
  const { children, door, events, pipes } = start(t);
  door.up = false;
  children[0].stdout.write(READY);
  await settle();
  assert.equal(door.pipe, pipes[0]);
  assert.deepEqual(events, ["ready"]);
  pipes[0].emit("close", "it ended");
  assert.equal(door.pipe, null);
  t.mock.timers.tick(2000);
  assert.equal(door.pipe, pipes[1]);
  children[0].emit("close", 1);
  assert.equal(pipes[1].closed, true);
  assert.equal(door.pipe, null);
});

test("goes around it when only the engine has no internet", async (t) => {
  const { children, pc, pipes } = start(t);
  children[0].stdout.write(READY);
  await settle();
  children[0].stdout.write('{"event":"offline"}\n');
  await settle();
  assert.equal(pipes.length, 0); // nor has the PC
  pc.online = true;
  children[0].stdout.write('{"event":"offline"}\n{"event":"offline"}\n');
  await settle();
  assert.equal(pipes.length, 1);
});

test("connects again, waiting longer each time", async (t) => {
  const { children, door, events } = start(t);
  children[0].stdout.write(READY);
  await settle();
  children[0].emit("close", 1);
  assert.equal(door.place, null);
  t.mock.timers.tick(3999);
  assert.equal(children.length, 1);
  t.mock.timers.tick(1);
  assert.equal(children.length, 2);
  children[1].emit("error", new Error("no wsl.exe"));
  children[1].emit("close", -1); // counts once
  t.mock.timers.tick(8000);
  assert.equal(children.length, 3);
  assert.deepEqual(events, ["ready", "lost", "lost"]);
});

test("goes around a network that gets blocked later, without a restart", async (t) => {
  const { children, wsl, door, pipes } = start(t);
  children[0].stdout.write(READY);
  await settle();
  const look = async (times) => { for (let n = 0; n < times; n += 1) { t.mock.timers.tick(15_000); await settle(); } };
  door.up = false;
  await look(2);
  assert.equal(pipes.length, 0);
  await look(1);
  assert.equal(door.pipe, pipes[0]);
  door.up = true; // reached through the pipe
  await look(8);
  assert.equal(wsl.stopped, 0);
  assert.equal(children.length, 1);
});

test("restarts an engine that stopped answering", async (t) => {
  const { children, wsl, door } = start(t);
  children[0].stdout.write(READY);
  await settle();
  door.up = false;
  for (let look = 0; look < 5; look += 1) { t.mock.timers.tick(15_000); await settle(); }
  assert.equal(wsl.stopped, 0);
  t.mock.timers.tick(15_000);
  await settle();
  assert.equal(wsl.stopped, 1);
  t.mock.timers.tick(30_000);
  assert.equal(children.length, 2);
});

test("restarts an engine that never got ready", async (t) => {
  const { wsl } = start(t);
  t.mock.timers.tick(180_000);
  await settle();
  assert.equal(wsl.stopped, 1);
});

test("stays stopped after quitting", async (t) => {
  const { children, link, wsl } = start(t);
  await link.stop();
  t.mock.timers.tick(600_000);
  assert.equal(children.length, 1);
  assert.equal(wsl.stopped, 1);
});

function alerts() {
  const raised = [];
  const watch = new Alerts(null, (alert) => raised.push(alert));
  const look = (seconds, status) => watch.look({ wake: 0, silent: false, newest_alert: null, ...status }, seconds * 1000);
  return { raised, look };
}
const PERSON = { id: 5, title: "Unknown person at Driveway", text: "Look first", urgent: true };

test("old alerts stay quiet and new ones are raised once", () => {
  const { raised, look } = alerts();
  look(100, { newest_alert: { ...PERSON, id: 4 } });
  look(102, { newest_alert: PERSON });
  look(104, { newest_alert: PERSON });
  assert.deepEqual(raised, [{ title: PERSON.title, text: PERSON.text, urgent: true, repeated: false }]);
});

test("the screen and the message for one alert sound once", () => {
  const { raised, look } = alerts();
  look(100, {});
  look(102, { wake: 50 });
  look(104, { wake: 50, newest_alert: PERSON });
  look(106, { wake: 60, newest_alert: PERSON });
  assert.deepEqual(raised.map(({ repeated }) => repeated), [false, true]);
  look(200, { wake: 70, newest_alert: PERSON });
  assert.equal(raised.length, 3);
});

test("silent mode raises nothing, then or later", () => {
  const { raised, look } = alerts();
  look(100, {});
  look(102, { silent: true, wake: 50, newest_alert: PERSON });
  look(104, { wake: 50, newest_alert: PERSON });
  assert.deepEqual(raised, []);
});

test("lets the TrueNAS take over before the PC sleeps or the app ends", async (t) => {
  const { children, link, wsl } = start(t);
  children[0].stdout.write(READY);
  await settle();
  link.leave();
  t.mock.timers.tick(61_000); // must not say that the PC is back
  await settle();
  const told = () => children[0].said.trim().split("\n").map(JSON.parse);
  assert.deepEqual(told().at(-1), { leaving: true });
  link.woke();
  await settle();
  assert.ok(told().at(-1).time);
  const ended = link.stop();
  await settle();
  assert.equal(wsl.stopped, 0);
  children[0].stdout.write('{"event":"left"}\n');
  await settle();
  await ended;
  assert.equal(wsl.stopped, 1);
});

test("does not wait for ever for an engine that hangs", async (t) => {
  const { children, link, wsl } = start(t);
  children[0].stdout.write(READY);
  await settle();
  const ended = link.stop();
  t.mock.timers.tick(5000);
  await ended;
  assert.equal(wsl.stopped, 1);
});
