"use strict";
// Keeps the engine running and tells it what only Windows knows.

const { EventEmitter } = require("node:events");
const net = require("node:net");
const readline = require("node:readline");

const { Pipe } = require("./pipe");

const FIRST_WAIT_MS = 2000;
const LONGEST_WAIT_MS = 30_000;
const TIME_MS = 60_000;
const LOOK_MS = 15_000;
// The engine may be busy for a moment. After this many looks it has stopped answering.
const MISSED = 6;
// Something on the PC, such as a VPN that connects, can block the network at any time. Going
// around it is quicker than a restart, and nothing that is being recorded gets lost.
const BLOCKED = 3;
const READY_MS = 180_000;
const STEADY_MS = 120_000;
// Where the engine downloads from. It asks whether it can get there, and so does the app.
const OUTSIDE = { host: "ghcr.io", port: 443 };
const OUTSIDE_MS = 8000;
// The engine gives this much to the TrueNAS, so that it takes over the cameras at once.
const LEAVE_MS = 4000;

/** Whether Windows itself has internet. */
function online() {
  return new Promise((resolve) => {
    const socket = net.connect(OUTSIDE);
    const end = (answer) => { socket.destroy(); resolve(answer); };
    socket.setTimeout(OUTSIDE_MS, () => end(false));
    socket.once("connect", () => end(true));
    socket.once("error", () => end(false));
  });
}

/** Emits "ready" and "lost". wsl and door are the modules of the same name. */
class Link extends EventEmitter {
  constructor(wsl, door, describe, log, parts = {}) {
    super();
    Object.assign(this, { wsl, door, describe, log, online, makePipe: (child) => new Pipe(child, log), ...parts });
    this.child = null;
    this.stopped = true;
    this.wait = FIRST_WAIT_MS;
    this.missed = 0;
    this.sent = null;
    this.leaving = false;
  }

  start() {
    if (!this.stopped) return;
    this.stopped = false;
    this.#connect();
    this.timers = [
      setInterval(() => { if (!this.leaving) this.#say({ time: Date.now() / 1000 }); }, TIME_MS),
      setInterval(() => this.#look(), LOOK_MS),
    ];
  }

  /** Say what has changed on the PC, if anything did. */
  update() {
    const now = this.describe();
    if (this.leaving || JSON.stringify(now) === this.sent) return;
    this.sent = JSON.stringify(now);
    this.#say({ ...now, time: Date.now() / 1000 });
  }

  /** Whether the router answers. Without it, the PC may be the one that is cut off. */
  tellLan(works) {
    this.#say({ lan: works });
  }

  /** The PC goes to sleep or the app ends. A TrueNAS that stands by can take over. */
  leave() {
    if (!this.door.place) return Promise.resolve();
    this.leaving = true;
    this.#say({ leaving: true });
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, LEAVE_MS);
      this.once("left", () => { clearTimeout(timer); resolve(); });
    });
  }

  /** After the PC slept, the engine's clock is behind. */
  woke() {
    this.leaving = false;
    this.#say({ time: Date.now() / 1000 });
    this.#look();
  }

  async stop() {
    if (!this.stopped) await this.leave();
    this.stopped = true;
    this.timers?.forEach(clearInterval);
    clearTimeout(this.retry);
    clearTimeout(this.late);
    this.door.place = null;
    this.#closePipe();
    this.child?.kill();
    this.child = null;
    await this.wsl.stop();
  }

  #say(what) {
    if (this.child?.stdin.writable) this.child.stdin.write(`${JSON.stringify(what)}\n`);
  }

  #connect() {
    const child = this.wsl.link();
    this.child = child;
    this.leaving = false;
    const started = Date.now();
    let ended = false;
    const end = (why) => {
      if (ended) return;
      ended = true;
      this.#ended(child, why, Date.now() - started);
    };
    child.on("error", (error) => end(error.message));
    child.on("close", (code) => end(`it ended with ${code}`));
    child.stdin.on("error", () => {});
    readline.createInterface({ input: child.stdout }).on("line", (line) => this.#heard(child, line));
    readline.createInterface({ input: child.stderr }).on("line", (line) => this.log(`engine: ${line}`));
    this.sent = null;
    this.update();
    this.late = setTimeout(() => this.#restart("it did not get ready"), READY_MS);
  }

  #heard(child, line) {
    if (child !== this.child) return;
    let told;
    try {
      told = JSON.parse(line);
    } catch {
      this.log(`engine: ${line}`);
      return;
    }
    if (told.event === "problem") {
      this.log(`engine: ${told.text}`);
      this.emit("problem", told.text);
    }
    if (told.event === "left") this.emit("left");
    if (told.event === "offline") {
      // Only this PC's internet being away is no reason. That comes back by itself.
      this.online().then((is) => { if (is && child === this.child) this.#usePipe("the engine has no internet"); });
    }
    if (told.event !== "ready") return;
    clearTimeout(this.late);
    this.missed = 0;
    this.door.place = { address: told.address, port: told.port, key: told.key };
    this.#reach(child);
  }

  async #reach(child) {
    // Once more, because Windows may still be busy with starting.
    const reached = await this.door.alive() || await this.door.alive();
    if (child !== this.child || this.stopped) return;
    if (!reached) this.#usePipe("nothing gets through to it");
    this.emit("ready");
  }

  /** Go around the network between Windows and the engine. */
  #usePipe(why) {
    if (this.door.pipe || this.stopped || !this.child) return;
    this.log(`The network to the engine is blocked, so the app goes around it: ${why}`);
    const program = this.wsl.pipe();
    readline.createInterface({ input: program.stderr }).on("line", (line) => this.log(`pipe: ${line}`));
    const pipe = this.makePipe(program);
    this.door.pipe = pipe;
    pipe.on("close", (reason) => {
      if (this.door.pipe !== pipe) return;
      this.log(`The way around the network was lost: ${reason}`);
      this.door.pipe = null;
      this.again = setTimeout(() => this.#usePipe("again"), FIRST_WAIT_MS);
    });
  }

  #closePipe() {
    clearTimeout(this.again);
    const { pipe } = this.door;
    this.door.pipe = null;
    pipe?.close();
  }

  #ended(child, why, lasted) {
    if (child !== this.child || this.stopped) return;
    clearTimeout(this.late);
    this.log(`The engine's connection was lost: ${why}`);
    this.child = null;
    this.door.place = null;
    this.#closePipe();
    this.emit("lost");
    this.wait = lasted > STEADY_MS ? FIRST_WAIT_MS : Math.min(this.wait * 2, LONGEST_WAIT_MS);
    this.retry = setTimeout(() => this.#connect(), this.wait);
  }

  async #look() {
    if (!this.door.place || this.stopped) return;
    const alive = await this.door.alive();
    this.missed = alive ? 0 : this.missed + 1;
    if (this.missed === BLOCKED) this.#usePipe("it stopped answering");
    if (this.missed >= MISSED) await this.#restart("it stopped answering");
  }

  async #restart(why) {
    this.missed = 0;
    this.log(`Restarting the engine: ${why}`);
    const child = this.child;
    try {
      await this.wsl.stop();
    } catch (error) {
      this.log(`Could not stop the engine: ${error.message}`);
    }
    child?.kill(); // ends the connection, which then starts again
  }
}

module.exports = { Link };
