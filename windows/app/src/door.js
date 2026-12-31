"use strict";
// The way into the engine. Its pages have no password, so no other program or computer may
// open them: the engine has one port, which asks for a key that only this program has.

const http = require("node:http");
const net = require("node:net");
const crypto = require("node:crypto");
const { pipeline } = require("node:stream");

const PAGES = { "127.0.0.1:8080": "control", "127.0.0.1:5000": "frigate" };
const PHONE_PORT = 8790;
const CONNECT_MS = 5000;
// The phone service answers 32 connections in all. One device may not take them all.
const PER_PHONE = 10;
const PHONE_IDLE_MS = 5 * 60_000;

class Door {
  constructor() {
    this.place = null; // { address, port, key }, once the engine is ready
    this.pipe = null; // see pipe.js, if the network to the engine is blocked
  }

  open(name) {
    const { address, port, key } = this.place ?? {};
    if (!key) return null;
    if (this.pipe) return this.pipe.open(name);
    const socket = net.connect({ host: address, port });
    const late = () => socket.destroy(new Error("The engine did not answer"));
    socket.setTimeout(CONNECT_MS, late);
    socket.once("connect", () => socket.setTimeout(0, late));
    socket.setNoDelay(true);
    socket.write(`${key} ${name}\n`);
    return socket;
  }

  /** Whether the engine can be reached at all, whatever its programs are doing. */
  alive() {
    if (this.pipe) return this.pipe.alive();
    return new Promise((resolve) => {
      const { address, port } = this.place ?? {};
      if (!port) return resolve(false);
      const socket = net.connect({ host: address, port });
      const end = (answer) => { socket.destroy(); resolve(answer); };
      socket.setTimeout(CONNECT_MS, () => end(false));
      socket.once("connect", () => end(true));
      socket.once("error", () => end(false));
    });
  }

  /** Wait for the dashboard. Resolves to false if the connection to the engine changes first. */
  async answers(wait = 1000) {
    const { place } = this;
    while (place && this.place === place) {
      try {
        await this.getJson("/api/status");
        return this.place === place;
      } catch {
        await new Promise((resolve) => { setTimeout(resolve, wait); });
      }
    }
    return false;
  }

  getJson(path, timeout = 20_000) {
    return this.#ask("GET", path, undefined, timeout);
  }

  postJson(path, body) {
    return this.#ask("POST", path, JSON.stringify(body), 20_000);
  }

  #ask(method, path, body, timeout) {
    return new Promise((resolve, reject) => {
      const socket = this.open("control");
      if (!socket) return reject(new Error("The engine is not ready"));
      const headers = { Host: "127.0.0.1:8080" };
      if (body !== undefined) Object.assign(headers, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) });
      const request = http.request({ method, path, headers, createConnection: () => socket }, (answer) => {
        let text = "";
        answer.setEncoding("utf8").on("data", (chunk) => { text += chunk; });
        answer.on("error", reject);
        answer.on("end", () => {
          try {
            if (answer.statusCode !== 200) throw new Error(`${path}: ${answer.statusCode}`);
            resolve(JSON.parse(text));
          } catch (error) {
            reject(error);
          }
        });
      });
      // As an option it would do nothing, because the connection is already there.
      request.setTimeout(timeout, () => request.destroy(new Error(`${path}: no answer`)));
      request.on("error", reject);
      request.end(body);
    });
  }
}

/**
 * A proxy for this program's window alone. The window keeps the addresses the pages were
 * made for, and can't reach anything else, such as a website.
 */
class WindowProxy {
  constructor(door) {
    this.door = door;
    this.user = crypto.randomBytes(12).toString("hex");
    this.password = crypto.randomBytes(24).toString("hex");
    this.expected = Buffer.from(`Basic ${Buffer.from(`${this.user}:${this.password}`).toString("base64")}`);
    this.server = http.createServer((request, answer) => this.#pass(request, answer));
    this.server.on("connect", (request, socket, head) => this.#tunnel(request, socket, head));
    this.server.on("clientError", (_error, socket) => socket.destroy());
    this.server.requestTimeout = 0; // the page holds some requests open
  }

  async start() {
    await new Promise((resolve, reject) => {
      this.server.once("error", reject);
      this.server.listen(0, "127.0.0.1", resolve);
    });
    this.port = this.server.address().port;
  }

  #allowed(request) {
    const given = Buffer.from(request.headers["proxy-authorization"] ?? "");
    return given.length === this.expected.length && crypto.timingSafeEqual(given, this.expected);
  }

  #pass(request, answer) {
    const refuse = (code, headers = {}) => {
      answer.writeHead(code, headers);
      answer.end();
    };
    if (!this.#allowed(request)) return refuse(407, { "Proxy-Authenticate": 'Basic realm="Secure Home"' });
    let url;
    try {
      url = new URL(request.url);
    } catch {
      return refuse(400);
    }
    const name = url.protocol === "http:" ? PAGES[url.host] : undefined;
    if (!name) return refuse(403);
    const socket = this.door.open(name);
    if (!socket) return refuse(503);
    const { "proxy-authorization": _secret, "proxy-connection": _hop, ...headers } = request.headers;
    const onward = http.request({ method: request.method, path: url.pathname + url.search, headers: { ...headers, connection: "close" }, createConnection: () => socket });
    onward.on("response", (response) => {
      const { connection: _connection, "keep-alive": _keep, ...kept } = response.headers;
      answer.writeHead(response.statusCode, kept);
      pipeline(response, answer, () => {});
    });
    onward.on("error", () => (answer.headersSent ? answer.destroy() : refuse(502)));
    // Closing a live view has to reach the camera, so that it can sleep again.
    answer.on("close", () => onward.destroy());
    pipeline(request, onward, () => {});
  }

  /** For the WebSockets of Frigate's page. */
  #tunnel(request, socket, head) {
    socket.on("error", () => socket.destroy());
    if (!this.#allowed(request)) {
      return socket.end('HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="Secure Home"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n');
    }
    const name = PAGES[request.url];
    const onward = name && this.door.open(name);
    if (!onward) return socket.end("HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    onward.once("connect", () => {
      socket.write("HTTP/1.1 200 OK\r\n\r\n");
      onward.write(head);
      join(socket, onward);
    });
    onward.on("error", () => socket.destroy());
  }
}

/** Pass everything on both ways. What was already sent still arrives when one side ends. */
function join(one, other) {
  pipeline(one, other, () => {});
  pipeline(other, one, () => {});
}

/**
 * Lets the phone app in from the PC's own network. The connection stays encrypted between
 * the phone and the engine, which only answers phones that were connected with a code.
 */
class PhoneEntrance {
  constructor(door, port = PHONE_PORT) {
    this.door = door;
    this.port = port;
    this.servers = new Map();
    this.open = new Map();
    this.problem = null;
  }

  /** Listen on exactly these addresses of the PC. */
  listenOn(addresses) {
    for (const [address, server] of this.servers) {
      if (addresses.includes(address)) continue;
      server.close();
      this.servers.delete(address);
    }
    for (const address of addresses) {
      if (this.servers.has(address)) continue;
      const server = net.createServer({ allowHalfOpen: true }, (socket) => this.#enter(socket));
      this.servers.set(address, server);
      server.on("listening", () => { this.problem = null; });
      server.on("error", (error) => {
        this.servers.delete(address); // tried again when the network is looked at next
        this.problem = error.code === "EADDRINUSE"
          ? `Another program uses port ${this.port}, so phones can't connect`
          : `Phones can't connect: ${error.message}`;
      });
      server.listen(this.port, address);
    }
  }

  #enter(socket) {
    const from = socket.remoteAddress;
    const count = this.open.get(from) ?? 0;
    socket.on("error", () => socket.destroy());
    const onward = count < PER_PHONE ? this.door.open("phones") : null;
    if (!onward) return socket.destroy();
    this.open.set(from, count + 1);
    socket.once("close", () => {
      const left = this.open.get(from) - 1;
      if (left) this.open.set(from, left);
      else this.open.delete(from);
    });
    socket.setTimeout(PHONE_IDLE_MS, () => socket.destroy()); // it walked out of range
    socket.setNoDelay(true);
    join(socket, onward);
  }

  close() {
    this.listenOn([]);
  }
}

module.exports = { Door, PER_PHONE, PhoneEntrance, WindowProxy };
