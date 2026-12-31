"use strict";
const assert = require("node:assert/strict");
const dgram = require("node:dgram");
const { EventEmitter, once } = require("node:events");
const http = require("node:http");
const net = require("node:net");
const { PassThrough } = require("node:stream");
const test = require("node:test");

const { Door } = require("../src/door");
const { Pipe, askWindows, isElsewhere } = require("../src/pipe");

// The pretend engine has nothing open that would keep the tests going.
let awake;
test.beforeEach(() => { awake = setInterval(() => {}, 1000); });
test.afterEach(() => clearInterval(awake));

const [OPEN, DATA, END, RESET, CREDIT, UDP, PING, PONG, OPENED] = [1, 2, 3, 4, 5, 6, 7, 8, 9];

/** The program in the engine, played by hand. */
function engine(options) {
  const child = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough(), kill() { child.killed = true; } });
  const heard = [];
  const news = new EventEmitter();
  let rest = Buffer.alloc(0);
  child.stdin.on("data", (chunk) => {
    rest = Buffer.concat([rest, chunk]);
    while (rest.length >= 9 && rest.length >= 9 + rest.readUInt32BE(5)) {
      const end = 9 + rest.readUInt32BE(5);
      heard.push({ id: rest.readUInt32BE(0), kind: rest.readUInt8(4), content: rest.subarray(9, end) });
      rest = rest.subarray(end);
      news.emit("part");
    }
  });
  const say = (id, kind, content = "") => {
    const body = Buffer.from(content);
    const head = Buffer.alloc(9);
    head.writeUInt32BE(id, 0);
    head.writeUInt8(kind, 4);
    head.writeUInt32BE(body.length, 5);
    child.stdout.write(Buffer.concat([head, body]));
  };
  const next = async (kind) => {
    for (;;) {
      const at = heard.findIndex((part) => part.kind === kind);
      if (at >= 0) return heard.splice(at, 1)[0];
      await once(news, "part");
    }
  };
  return { child, heard, say, next, pipe: new Pipe(child, () => {}, options) };
}

test("a page is asked for through the pipe", async () => {
  const { pipe, say, next } = engine();
  const request = http.get({ path: "/api/status", headers: { Host: "127.0.0.1:8080" }, createConnection: () => pipe.open("control"), timeout: 5000 });
  const { id, content } = await next(OPEN);
  assert.deepEqual(JSON.parse(content), { place: "control" });
  assert.match(String((await next(DATA)).content), /^GET \/api\/status/);
  const response = once(request, "response");
  say(id, OPENED);
  say(id, DATA, "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"ok\"");
  say(id, DATA, ":true}");
  say(id, END);
  const [answer] = await response;
  let text = "";
  for await (const chunk of answer) text += chunk;
  assert.equal(text, '{"ok":true}');
});

test("a held request that gets no answer runs out", async () => {
  const { pipe, say, next } = engine();
  const door = Object.assign(new Door(), { place: { key: "k" }, pipe });
  const asked = assert.rejects(door.getJson("/api/status", 50), /no answer/);
  say((await next(OPEN)).id, OPENED);
  await asked;
  await next(RESET);
});

test("does not send more than the engine has room for", async () => {
  const { pipe, heard, say, next } = engine();
  const socket = pipe.open("control");
  const { id } = await next(OPEN);
  socket.write(Buffer.alloc(3 * 1024 * 1024));
  await new Promise((resolve) => { setTimeout(resolve, 100); });
  const sent = () => heard.filter(({ kind }) => kind === DATA).reduce((sum, { content }) => sum + content.length, 0);
  assert.equal(sent(), 1024 * 1024);
  const room = Buffer.alloc(4);
  room.writeUInt32BE(2 * 1024 * 1024);
  say(id, CREDIT, room);
  await new Promise((resolve) => { setTimeout(resolve, 100); });
  assert.equal(sent(), 3 * 1024 * 1024);
  socket.destroy();
});

test("connects to a camera for the engine, and tells when it can't", async (t) => {
  const camera = net.createServer({ allowHalfOpen: true }, async (socket) => {
    const [data] = await once(socket, "data");
    socket.end(`camera got ${data}`);
  }).listen(0, "127.0.0.1");
  await once(camera, "listening");
  const { port } = camera.address();
  t.after(() => camera.close());
  const { say, next } = engine({ allowed: () => true });
  say(2, OPEN, JSON.stringify({ host: "127.0.0.1", port }));
  await next(OPENED);
  say(2, DATA, "hello");
  say(2, END);
  assert.equal(String((await next(DATA)).content), "camera got hello");
  assert.equal((await next(END)).id, 2);
  camera.close();
  say(4, OPEN, JSON.stringify({ host: "127.0.0.1", port: 1 }));
  assert.equal((await next(RESET)).id, 4);
});

test("the engine can't reach what only listens for this PC", async () => {
  assert.equal(isElsewhere("127.0.0.1"), false);
  assert.equal(isElsewhere("0.0.0.0"), false);
  assert.equal(isElsewhere("239.255.255.250"), false);
  assert.equal(isElsewhere("192.0.2.77"), true);
  const { say, next } = engine();
  say(2, OPEN, JSON.stringify({ host: "127.0.0.1", port: 80 }));
  await next(RESET);
});

test("asks a camera over UDP and brings the answer back", async (t) => {
  const camera = dgram.createSocket("udp4");
  camera.on("message", (data, from) => camera.send(`${data}, no`, from.port, from.address));
  camera.bind(0, "127.0.0.1");
  await once(camera, "listening");
  const { child, say, next, pipe } = engine({ allowed: () => true });
  t.after(() => { camera.close(); pipe.close(); assert.ok(child.killed); });
  const { port } = camera.address();
  const where = Buffer.from([127, 0, 0, 1, port >> 8, port & 255]);
  say(6, UDP, Buffer.concat([where, Buffer.from("asleep?")]));
  const { id, content } = await next(UDP);
  assert.equal(id, 6);
  assert.deepEqual(content.subarray(0, 6), where);
  assert.equal(String(content.subarray(6)), "asleep?, no");
});

const QUESTION = Buffer.from("abcd01000001000000000000046768637202696f0000010001", "hex");

test("Windows answers for names", async () => {
  const names = (question) => askWindows(question, async (name) => { assert.equal(name, "ghcr.io"); return [{ address: "140.82.112.34" }]; });
  const { say, next } = engine({ names });
  say(8, UDP, Buffer.concat([Buffer.from([0, 0, 0, 0, 0, 53]), QUESTION]));
  const { content } = await next(UDP);
  const answer = content.subarray(6);
  assert.equal(answer.readUInt16BE(0), 0xabcd);
  assert.equal(answer.readUInt16BE(6), 1);
  assert.deepEqual([...answer.subarray(-4)], [140, 82, 112, 34]);
  const failed = await askWindows(QUESTION, async () => { throw new Error("ENOTFOUND"); });
  assert.equal(failed.readUInt16BE(2) & 15, 2);
});

test("notices when the engine is gone", async () => {
  const { child, pipe, say, next } = engine();
  const asked = pipe.alive();
  say((await next(PING)).id, PONG);
  assert.equal(await asked, true);
  const socket = pipe.open("control");
  const lost = once(socket, "error");
  const waiting = pipe.alive();
  child.emit("close", 1);
  assert.equal(await waiting, false);
  await lost;
  assert.equal(await pipe.alive(), false);
});
