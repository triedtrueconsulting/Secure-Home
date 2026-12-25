"use strict";
const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");
const test = require("node:test");

const { Door, PER_PHONE, PhoneEntrance, WindowProxy } = require("../src/door");

const listening = (server) => new Promise((resolve) => { server.listen(0, "127.0.0.1", () => resolve(server.address().port)); });

/** A pretend engine: checks the key, then hands the connection to the named place. */
async function engine(t, places) {
  const sockets = new Set();
  const server = net.createServer((socket) => {
    sockets.add(socket);
    socket.on("error", () => {});
    socket.on("close", () => sockets.delete(socket));
    socket.once("readable", () => {
      const data = socket.read();
      const end = data.indexOf("\n");
      const [key, place] = data.subarray(0, end).toString().split(" ");
      if (key !== "secret" || !places[place]) return socket.destroy();
      socket.unshift(data.subarray(end + 1));
      places[place](socket);
    });
  });
  const door = new Door();
  door.place = { address: "127.0.0.1", port: await listening(server), key: "secret" };
  t.after(() => { sockets.forEach((socket) => socket.destroy()); server.close(); });
  return door;
}

const pages = (answer) => {
  const server = http.createServer(answer);
  return (socket) => server.emit("connection", socket);
};

function ask(proxy, { url, signedIn = true, method = "GET", body }) {
  const headers = signedIn ? { "Proxy-Authorization": `Basic ${Buffer.from(`${proxy.user}:${proxy.password}`).toString("base64")}` } : {};
  return new Promise((resolve, reject) => {
    const request = http.request({ host: "127.0.0.1", port: proxy.port, path: url, method, headers, agent: false }, (answer) => {
      let text = "";
      answer.on("data", (chunk) => { text += chunk; }).on("end", () => resolve({ code: answer.statusCode, text }));
    });
    request.on("error", reject);
    request.end(body);
  });
}

async function windowProxy(t, door) {
  const proxy = new WindowProxy(door);
  await proxy.start();
  t.after(() => { proxy.server.closeAllConnections(); proxy.server.close(); });
  return proxy;
}

test("the window's proxy passes on only our pages, with its password", async (t) => {
  const door = await engine(t, {
    control: pages((request, answer) => {
      let body = "";
      request.on("data", (chunk) => { body += chunk; }).on("end", () => answer.end(`${request.method} ${request.url} ${body} ${request.headers["proxy-authorization"]}`));
    }),
  });
  const proxy = await windowProxy(t, door);
  assert.deepEqual(await ask(proxy, { url: "http://127.0.0.1:8080/api/status?a=1", method: "POST", body: "hi" }), { code: 200, text: "POST /api/status?a=1 hi undefined" });
  assert.equal((await ask(proxy, { url: "http://127.0.0.1:8080/", signedIn: false })).code, 407);
  assert.equal((await ask(proxy, { url: "http://example.com/" })).code, 403);
  assert.equal((await ask(proxy, { url: "/no-address" })).code, 400);
  door.place = null;
  assert.equal((await ask(proxy, { url: "http://127.0.0.1:8080/" })).code, 503);
});

test("closing a live view reaches the engine", async (t) => {
  let closed;
  const ended = new Promise((resolve) => { closed = resolve; });
  const door = await engine(t, { control: pages((_request, answer) => { answer.write("video"); answer.on("close", closed); }) });
  const proxy = await windowProxy(t, door);
  const headers = { "Proxy-Authorization": proxy.expected.toString() };
  const request = http.get({ host: "127.0.0.1", port: proxy.port, path: "http://127.0.0.1:8080/live", headers, agent: false }, (answer) => {
    answer.on("error", () => {});
    answer.once("data", () => request.destroy());
  });
  request.on("error", () => {});
  await ended;
});

test("tunnels carry both ways and need the password", async (t) => {
  const door = await engine(t, { frigate: (socket) => socket.pipe(socket) });
  const proxy = await windowProxy(t, door);
  const tunnel = (place, headers) => new Promise((resolve) => {
    const request = http.request({ host: "127.0.0.1", port: proxy.port, method: "CONNECT", path: place, headers, agent: false });
    request.on("connect", (answer, socket) => resolve({ code: answer.statusCode, socket }));
    request.end();
  });
  const headers = { "Proxy-Authorization": proxy.expected.toString() };
  assert.equal((await tunnel("127.0.0.1:5000", {})).code, 407);
  assert.equal((await tunnel("example.com:443", headers)).code, 403);
  const { code, socket } = await tunnel("127.0.0.1:5000", headers);
  assert.equal(code, 200);
  socket.write("ping");
  assert.equal(await new Promise((resolve) => socket.once("data", String).once("data", (data) => resolve(String(data)))), "ping");
  socket.destroy();
});

test("asks the engine for its state", async (t) => {
  const door = await engine(t, { control: pages((request, answer) => { answer.statusCode = request.url === "/good" ? 200 : 500; answer.end('{"wake":1}'); }) });
  assert.deepEqual(await door.getJson("/good"), { wake: 1 });
  await assert.rejects(door.getJson("/bad"), /500/);
  await assert.rejects(door.postJson("/bad", {}), /500/);
  assert.equal(await door.alive(), true);
  door.place = null;
  assert.equal(await door.alive(), false);
  await assert.rejects(door.getJson("/good"), /not ready/);
});

test("waits until the dashboard answers", async (t) => {
  let asked = 0;
  const door = await engine(t, { control: pages((_request, answer) => { asked += 1; answer.statusCode = asked < 3 ? 502 : 200; answer.end("{}"); }) });
  assert.equal(await door.answers(5), true);
  assert.equal(asked, 3);
  asked = -1000;
  const waiting = door.answers(5);
  door.place = null;
  assert.equal(await waiting, false);
});

test("one phone can't take every connection", async (t) => {
  const door = await engine(t, { phones: (socket) => socket.pipe(socket) });
  const probe = net.createServer();
  const port = await listening(probe);
  await new Promise((resolve) => { probe.close(resolve); });
  const phones = new PhoneEntrance(door, port);
  phones.listenOn(["127.0.0.1"]);
  phones.listenOn(["127.0.0.1"]); // the same network again changes nothing
  await new Promise((resolve) => { setTimeout(resolve, 100); });
  const sockets = [];
  const call = () => new Promise((resolve) => {
    const socket = net.connect(port, "127.0.0.1");
    sockets.push(socket);
    socket.on("error", () => {});
    socket.once("data", (data) => resolve(String(data)));
    socket.once("close", () => resolve("closed"));
    socket.write("hello");
  });
  const answers = [];
  for (let number = 0; number <= PER_PHONE; number += 1) answers.push(await call());
  assert.deepEqual(answers, [...Array(PER_PHONE).fill("hello"), "closed"]);
  sockets[0].destroy();
  await new Promise((resolve) => { setTimeout(resolve, 100); });
  assert.equal(await call(), "hello");
  sockets.forEach((socket) => socket.destroy());
  phones.close();
  assert.equal(phones.servers.size, 0);
});
