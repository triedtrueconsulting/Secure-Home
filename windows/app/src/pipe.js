"use strict";
// A second way into the engine, for when a VPN or a firewall blocks the network between
// Windows and the engine. It runs through the input and output of a program in the engine:
// usb-os/secure_home/windows_pipe.py, which also explains the parts that go through it.
// The engine's own connections, to the internet and to the cameras, are made here too.

const dgram = require("node:dgram");
const dns = require("node:dns");
const { EventEmitter } = require("node:events");
const net = require("node:net");
const os = require("node:os");
const { Duplex } = require("node:stream");

const [OPEN, DATA, END, RESET, CREDIT, UDP, PING, PONG, OPENED] = [1, 2, 3, 4, 5, 6, 7, 8, 9];
const HEAD = 9;
const WINDOW = 1024 * 1024; // the same as in windows_pipe.py
const CHUNK = 64 * 1024;
const CONNECT_MS = 15_000;
const PING_MS = 5000;
const FLOW_MS = 60_000;
const NAMES_MS = 1500;
const NAMES_PORT = 53;
const A = 1;

/** One connection through the pipe. Enough like a net.Socket for http and pipeline. */
class PipeSocket extends Duplex {
  #credit = WINDOW;
  #waiting = null;
  #used = 0;
  #timer = null;
  #timeout = 0;

  constructor(owner, id, allowHalfOpen = false) {
    super({ allowHalfOpen, readableHighWaterMark: CHUNK, writableHighWaterMark: CHUNK });
    Object.assign(this, { owner, id, connecting: true });
  }

  _write(chunk, _encoding, done) {
    this.#touch();
    const part = chunk.subarray(0, Math.min(this.#credit, CHUNK));
    if (part.length) {
      this.#credit -= part.length;
      this.owner.send(this.id, DATA, part);
    }
    if (part.length === chunk.length) return this.owner.whenFree(done);
    this.#waiting = () => this._write(chunk.subarray(part.length), null, done);
    if (this.#credit > 0) this.#go();
  }

  _final(done) {
    this.owner.send(this.id, END);
    done();
  }

  _read() {
    if (!this.#used) return;
    const size = Buffer.alloc(4);
    size.writeUInt32BE(this.#used);
    this.#used = 0;
    this.owner.send(this.id, CREDIT, size);
  }

  _destroy(error, done) {
    clearTimeout(this.#timer);
    this.owner.forget(this);
    done(error);
  }

  #go() {
    const next = this.#waiting;
    this.#waiting = null;
    if (next) this.owner.whenFree(next);
  }

  take(kind, content) {
    this.#touch();
    if (kind === DATA) {
      this.#used += content.length;
      this.push(content);
    } else if (kind === END) {
      this.push(null);
    } else if (kind === CREDIT) {
      this.#credit += content.readUInt32BE(0);
      this.#go();
    } else if (kind === OPENED) {
      this.connecting = false;
      this.emit("connect");
    } else if (kind === RESET) {
      this.lost = true;
      this.destroy(this.readableEnded ? undefined : Object.assign(new Error("The connection was closed"), { code: "ECONNRESET" }));
    }
  }

  // What http asks of a socket

  #touch() {
    if (!this.#timeout) return;
    clearTimeout(this.#timer);
    this.#timer = setTimeout(() => this.emit("timeout"), this.#timeout);
  }

  setTimeout(milliseconds, listener) {
    if (this.destroyed) return this;
    clearTimeout(this.#timer);
    this.#timeout = milliseconds;
    if (listener) {
      if (milliseconds) this.once("timeout", listener);
      else this.removeListener("timeout", listener);
    }
    this.#touch();
    return this;
  }

  setNoDelay() { return this; }

  setKeepAlive() { return this; }

  ref() { return this; }

  unref() { return this; }
}

/** Emits "close" when the program in the engine has ended. child is that program. */
class Pipe extends EventEmitter {
  constructor(child, log, { names = lookUp, allowed = isElsewhere } = {}) {
    super();
    Object.assign(this, { child, log, names, allowed });
    this.next = 1; // the engine's own are even
    this.streams = new Map();
    this.flows = new Map();
    this.pings = new Map();
    this.free = [];
    this.rest = [];
    this.length = 0;
    this.closed = false;
    child.stdin.on("error", () => {});
    child.stdin.on("drain", () => { for (const next of this.free.splice(0)) next(); });
    child.stdout.on("data", (chunk) => this.#read(chunk));
    child.on("error", (error) => this.#end(error.message));
    child.on("close", (code) => this.#end(`it ended with ${code}`));
  }

  send(id, kind, content = Buffer.alloc(0)) {
    if (this.closed) return;
    const head = Buffer.alloc(HEAD);
    head.writeUInt32BE(id, 0);
    head.writeUInt8(kind, 4);
    head.writeUInt32BE(content.length, 5);
    this.child.stdin.write(Buffer.concat([head, content]));
  }

  /** Once the engine has taken what was sent before. */
  whenFree(next) {
    if (this.child.stdin.writableNeedDrain && !this.closed) this.free.push(next);
    else process.nextTick(next);
  }

  /** Like Door.open: a connection to a place in the engine. */
  open(place) {
    this.next += 2;
    const socket = new PipeSocket(this, this.next);
    this.streams.set(socket.id, socket);
    this.send(socket.id, OPEN, Buffer.from(JSON.stringify({ place })));
    if (this.closed) socket.destroy(new Error("The engine is not ready"));
    const late = () => socket.destroy(new Error("The engine did not answer"));
    socket.setTimeout(CONNECT_MS, late);
    socket.once("connect", () => socket.setTimeout(0, late));
    return socket;
  }

  alive() {
    return new Promise((resolve) => {
      this.next += 2;
      const id = this.next;
      const end = (answer) => {
        clearTimeout(timer);
        this.pings.delete(id);
        resolve(answer);
      };
      const timer = setTimeout(() => end(false), PING_MS);
      this.pings.set(id, end);
      this.send(id, PING);
      if (this.closed) end(false);
    });
  }

  forget(socket) {
    if (!this.streams.delete(socket.id)) return;
    // After a normal end, it could cut off what the engine is still passing on.
    const ended = socket.readableEnded && socket.writableFinished;
    if (!ended && !socket.lost) this.send(socket.id, RESET);
  }

  close() {
    this.child.kill();
    this.#end("closed");
  }

  #end(why) {
    if (this.closed) return;
    this.closed = true;
    for (const end of this.pings.values()) end(false);
    for (const socket of [...this.streams.values()]) socket.destroy(new Error("The engine was lost"));
    for (const { socket } of this.flows.values()) socket.close();
    this.flows.clear();
    for (const next of this.free.splice(0)) next();
    this.emit("close", why);
  }

  #read(chunk) {
    this.rest.push(chunk);
    this.length += chunk.length;
    if (this.length < (this.wanted ?? HEAD)) return;
    let data = this.rest.length === 1 ? chunk : Buffer.concat(this.rest);
    this.wanted = HEAD;
    while (data.length >= HEAD) {
      const end = HEAD + data.readUInt32BE(5);
      if (data.length < end) {
        this.wanted = end;
        break;
      }
      this.#take(data.readUInt32BE(0), data.readUInt8(4), data.subarray(HEAD, end));
      data = data.subarray(end);
    }
    this.rest = data.length ? [data] : [];
    this.length = data.length;
  }

  #take(id, kind, content) {
    if (kind === PONG) this.pings.get(id)?.(true);
    else if (kind === UDP) this.#send(id, content);
    else if (kind === OPEN) this.#leave(id, JSON.parse(content));
    else this.streams.get(id)?.take(kind, content);
  }

  /** A program in the engine wants to connect to somewhere. */
  #leave(id, { host, port }) {
    const inside = new PipeSocket(this, id, true);
    this.streams.set(id, inside);
    inside.on("error", () => {});
    const go = (address) => {
      if (inside.destroyed) return;
      if (!address) return inside.destroy();
      const outside = net.connect({ host: address, port, allowHalfOpen: true });
      outside.setNoDelay(true);
      const timer = setTimeout(() => outside.destroy(), CONNECT_MS);
      outside.once("connect", () => {
        clearTimeout(timer);
        this.send(id, OPENED);
      });
      outside.on("error", (error) => inside.destroy(error));
      outside.once("close", () => clearTimeout(timer));
      inside.once("close", () => outside.destroy());
      // Not with pipeline, which would end both ways as soon as one has ended.
      inside.pipe(outside);
      outside.pipe(inside);
    };
    // Names too long for UDP are asked for this way, always from Windows' own servers.
    if (port === NAMES_PORT) go(servers()[0]?.host);
    else go(this.allowed(host) ? host : null);
  }

  /** Something in the engine sent this over UDP. */
  #send(id, content) {
    const host = [...content.subarray(0, 4)].join(".");
    const port = content.readUInt16BE(4);
    const message = Buffer.from(content.subarray(6));
    const back = (answer, from) => {
      const head = Buffer.from([...from.address.split(".").map(Number), 0, 0]);
      head.writeUInt16BE(from.port, 4);
      this.send(id, UDP, Buffer.concat([head, answer]));
    };
    if (host === "0.0.0.0") {
      this.names(message).then((answer) => { if (answer) back(answer, { address: host, port }); }, () => {});
      return;
    }
    if (!this.allowed(host)) return;
    let flow = this.flows.get(id);
    if (!flow) {
      const socket = dgram.createSocket("udp4");
      flow = { socket };
      this.flows.set(id, flow);
      socket.on("error", () => {});
      socket.on("message", back);
    }
    clearTimeout(flow.timer);
    flow.timer = setTimeout(() => {
      this.flows.delete(id);
      flow.socket.close();
    }, FLOW_MS);
    flow.timer.unref();
    flow.socket.send(message, port, host, () => {});
  }
}

/** The engine must not reach the programs of this PC that only listen for the PC itself. */
function isElsewhere(host) {
  if (/^(0|127|22[4-9]|23\d|255)\./.test(host)) return false;
  return !Object.values(os.networkInterfaces()).flat().some(({ address }) => address === host);
}

// Names

/** The servers that Windows uses now. */
function servers() {
  return new dns.Resolver().getServers().map((text) => {
    const [, six, port] = /^\[(.+)\]:(\d+)$/.exec(text) ?? [];
    if (six) return { host: six, port: Number(port) };
    if (net.isIPv6(text)) return { host: text, port: NAMES_PORT };
    const [host, four] = text.split(":");
    return { host, port: Number(four ?? NAMES_PORT) };
  });
}

/** Pass a question on to Windows' servers. If none answers, ask Windows itself. */
function lookUp(question) {
  return new Promise((resolve) => {
    const sockets = [];
    const end = (answer) => {
      clearTimeout(timer);
      for (const socket of sockets.splice(0)) socket.close();
      resolve(answer);
    };
    const timer = setTimeout(() => askWindows(question).then(end, () => end(null)), NAMES_MS);
    for (const { host, port } of servers().slice(0, 4)) {
      const socket = dgram.createSocket(net.isIPv6(host) ? "udp6" : "udp4");
      sockets.push(socket);
      socket.on("error", () => {});
      socket.on("message", (answer) => {
        if (answer.length >= 12 && answer.readUInt16BE(0) === question.readUInt16BE(0)) end(answer);
      });
      socket.send(question, port, host, () => {});
    }
  });
}

/** Windows also knows names that only a VPN or a filter program can look up. */
async function askWindows(question, lookup = dns.promises.lookup) {
  let at = 12;
  const labels = [];
  while (question[at]) {
    labels.push(question.toString("latin1", at + 1, at + 1 + question[at]));
    at += question[at] + 1;
  }
  const end = at + 5;
  const type = question.readUInt16BE(at + 1);
  const found = type === A ? await lookup(labels.join("."), { all: true, family: 4 }).catch(() => null) : [];
  const head = Buffer.from(question.subarray(0, 12));
  head.writeUInt16BE(found ? 0x8180 : 0x8182, 2); // 2 is "try again later"
  head.writeUInt16BE(1, 4);
  head.writeUInt16BE(found?.length ?? 0, 6);
  head.writeUInt32BE(0, 8);
  const answers = (found ?? []).map(({ address }) =>
    Buffer.from([0xc0, 12, 0, A, 0, 1, 0, 0, 0, 60, 0, 4, ...address.split(".").map(Number)]));
  return Buffer.concat([head, question.subarray(12, end), ...answers]);
}

module.exports = { Pipe, askWindows, isElsewhere };
