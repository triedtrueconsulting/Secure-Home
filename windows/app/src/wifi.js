"use strict";
// Lends the PC's Wi-Fi to the engine for the first setup of a camera. A new camera has a
// Wi-Fi of its own, and the engine inside Windows can neither join it nor reach it.

const net = require("node:net");

const RETRY_MS = 2000;
const HELD_MS = 40_000; // the engine holds a request for up to 25 seconds
const SCRIPT_MS = 180_000;
const SPARE = 3; // connections that wait for the engine to ask the camera something
const CAMERA_PORT = 443;
const CAMERA_MS = 10_000;
// Whatever happens to the engine, the PC gets its own Wi-Fi back after this.
const LONGEST_MS = 6 * 60_000;
const BACK_TRIES = 3;
const IDENTIFIER = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const HARDWARE = /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/;

const REASONS = {
  "no-adapter": "This PC has no Wi-Fi that Windows can use. Plug in a USB Wi-Fi adapter, wait a minute and try again",
  off: "Wi-Fi is turned off on this PC. Turn it on with the Wi-Fi icon next to the clock",
  denied: "Windows does not let apps see Wi-Fi networks. Open Settings, Privacy, Location, and turn on location for this device and for desktop apps",
  join: "This PC could not join the camera's Wi-Fi. Turn the camera off and on, and try again",
  address: "The camera's Wi-Fi gave this PC no address. Turn the camera off and on, and try again",
  other: "Another device uses the same Wi-Fi name as the camera, so nothing was sent. Try again closer to the camera",
  back: "This PC did not get back on its own Wi-Fi. Click the Wi-Fi icon next to the clock and connect it again",
};

const packed = (text) => Buffer.from(text, "utf8").toString("base64");

class Wifi {
  /**
   * run(...words) runs setup/wifi.ps1. settings remembers the PC's own Wi-Fi, in case the
   * app or the PC stops halfway.
   */
  constructor({ door, run, settings, log, port = CAMERA_PORT }) {
    Object.assign(this, { door, run, settings, log, port });
    this.running = false;
    this.camera = null; // { address, camera } while on a camera's Wi-Fi
    this.waiting = new Set();
  }

  /** Whether the PC may be on another network than usual. */
  get busy() {
    return Boolean(this.settings.values.wifiBorrowed);
  }

  async start() {
    if (this.running) return;
    this.running = true;
    if (this.busy) await this.leave().catch((error) => this.log(`Wi-Fi: ${error.message}`));
    let after = 0;
    while (this.running) {
      try {
        const { id, order } = await this.door.getJson(`/api/wifi?after=${after}`, HELD_MS);
        if (id === after) continue;
        after = id;
        if (order) await this.#carryOut(id, order);
      } catch {
        await new Promise((resolve) => { setTimeout(resolve, RETRY_MS); }); // the engine is starting
      }
    }
  }

  async stop() {
    this.running = false;
    if (this.busy) await this.leave();
  }

  async #carryOut(id, order) {
    let said;
    try {
      const actions = { scan: () => this.scan(order), join: () => this.join(order), leave: () => this.leave() };
      if (!Object.hasOwn(actions, order.do)) throw new Error("Unknown order");
      said = { result: await actions[order.do]() ?? {} };
    } catch (error) {
      this.log(`Wi-Fi, ${order.do}: ${error.message}`);
      said = { problem: error.said ?? "Windows could not use the Wi-Fi. Restart the PC and try again" };
    }
    await this.door.postJson("/api/wifi/done", { id, ...said });
  }

  async #ask(...words) {
    const { stdout } = await this.run(words, SCRIPT_MS);
    const answer = JSON.parse(stdout);
    if (answer.problem) throw Object.assign(new Error(answer.detail || answer.problem), { said: REASONS[answer.problem] });
    return answer;
  }

  async scan({ name, times }) {
    const words = ["-Do", "scan", "-Times", String(Math.min(Number(times) || 1, 5))];
    if (name) words.push("-Name", packed(String(name)));
    const { adapter, networks } = await this.#ask(...words);
    return { networks, own: adapter.connected ? adapter.ssid : null };
  }

  async join({ name, bssid }) {
    if (!HARDWARE.test(bssid)) throw new Error("Not a hardware address");
    if (this.busy) await this.leave();
    const { adapter } = await this.#ask("-Do", "status");
    // Written down first: from here on, the PC may be without its own network.
    this.settings.save({ wifiBorrowed: { id: adapter.id, profile: adapter.connected ? adapter.profile : null } });
    clearTimeout(this.late);
    this.late = setTimeout(() => this.leave().catch((error) => this.log(`Wi-Fi: ${error.message}`)), LONGEST_MS);
    try {
      this.camera = await this.#ask("-Do", "join", "-Adapter", adapter.id, "-Name", packed(String(name)), "-Bssid", bssid);
    } catch (error) {
      await this.leave().catch((problem) => this.log(`Wi-Fi: ${problem.message}`));
      throw error;
    }
    for (let i = 0; i < SPARE; i++) this.#wait();
  }

  /** The PC's own Wi-Fi again. */
  async leave() {
    // The engine and the clock may both ask for it.
    this.leaving ??= this.#leave().finally(() => { this.leaving = null; });
    return this.leaving;
  }

  async #leave() {
    clearTimeout(this.late);
    this.camera = null;
    for (const socket of this.waiting) socket.destroy();
    const borrowed = this.settings.values.wifiBorrowed;
    if (!borrowed) return;
    if (!IDENTIFIER.test(borrowed.id)) return this.settings.save({ wifiBorrowed: null });
    const words = ["-Do", "leave", "-Adapter", borrowed.id];
    if (borrowed.profile) words.push("-Profile64", packed(borrowed.profile));
    for (let left = BACK_TRIES; ; left--) {
      try {
        await this.#ask(...words);
        break;
      } catch (error) {
        if (left > 1) continue;
        // Trying for ever would fight with the owner, who may have chosen another network.
        this.settings.save({ wifiBorrowed: null });
        throw error;
      }
    }
    this.settings.save({ wifiBorrowed: null });
  }

  /** A connection to the engine that becomes one to the camera once the engine uses it. */
  #wait() {
    const place = this.camera;
    if (!place) return;
    const inside = this.door.open("camera");
    if (!inside) return;
    this.waiting.add(inside);
    let outside = null;
    inside.on("error", () => {});
    inside.once("close", () => {
      this.waiting.delete(inside);
      outside?.destroy();
      // Only this one was lost. The camera may still be asked.
      if (!outside) setTimeout(() => { if (this.camera === place) this.#wait(); }, 500);
    });
    inside.once("data", (first) => {
      inside.pause();
      this.#wait();
      // From the Wi-Fi's own address, so that it can't go out by the PC's cable.
      outside = net.connect({ host: place.camera, port: this.port, localAddress: place.address });
      outside.setTimeout(CAMERA_MS, () => { if (outside.connecting) outside.destroy(); });
      outside.on("error", (error) => { this.log(`The camera: ${error.message}`); });
      outside.once("close", () => inside.destroy());
      outside.write(first);
      inside.pipe(outside);
      outside.pipe(inside);
    });
  }
}

module.exports = { REASONS, Wifi };
