"use strict";
// Keeps the engine running and tells it what only Windows knows.

const { EventEmitter } = require("node:events");
const readline = require("node:readline");

const FIRST_WAIT_MS = 2000;
const LONGEST_WAIT_MS = 30_000;
const TIME_MS = 60_000;
const LOOK_MS = 15_000;
// The engine may be busy for a moment. After this many looks it has stopped answering.
const MISSED = 6;
const READY_MS = 180_000;
const STEADY_MS = 120_000;

/** Emits "ready" and "lost". wsl and door are the modules of the same name. */
class Link extends EventEmitter {
  constructor(wsl, door, describe, log) {
    super();
    Object.assign(this, { wsl, door, describe, log });
    this.child = null;
    this.stopped = true;
    this.wait = FIRST_WAIT_MS;
    this.missed = 0;
    this.sent = null;
  }

  start() {
    if (!this.stopped) return;
    this.stopped = false;
    this.#connect();
    this.timers = [
      setInterval(() => this.#say({ time: Date.now() / 1000 }), TIME_MS),
      setInterval(() => this.#look(), LOOK_MS),
    ];
  }

  /** Say what has changed on the PC, if anything did. */
  update() {
    const now = this.describe();
    if (JSON.stringify(now) === this.sent) return;
    this.sent = JSON.stringify(now);
    this.#say({ ...now, time: Date.now() / 1000 });
  }

  /** After the PC slept, the engine's clock is behind. */
  woke() {
    this.#say({ time: Date.now() / 1000 });
    this.#look();
  }

  async stop() {
    this.stopped = true;
    this.timers?.forEach(clearInterval);
    clearTimeout(this.retry);
    clearTimeout(this.late);
    this.door.place = null;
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
    if (told.event !== "ready") return;
    clearTimeout(this.late);
    this.missed = 0;
    this.door.place = { address: told.address, port: told.port, key: told.key };
    this.emit("ready");
  }

  #ended(child, why, lasted) {
    if (child !== this.child || this.stopped) return;
    clearTimeout(this.late);
    this.log(`The engine's connection was lost: ${why}`);
    this.child = null;
    this.door.place = null;
    this.emit("lost");
    this.wait = lasted > STEADY_MS ? FIRST_WAIT_MS : Math.min(this.wait * 2, LONGEST_WAIT_MS);
    this.retry = setTimeout(() => this.#connect(), this.wait);
  }

  async #look() {
    if (!this.door.place || this.stopped) return;
    const alive = await this.door.alive();
    this.missed = alive ? 0 : this.missed + 1;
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
