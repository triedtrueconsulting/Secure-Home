"use strict";
// Plays the sound buttons through the PC's speaker, because the engine has none.

const RETRY_MS = 2000;
const HELD_MS = 40_000; // the engine holds a request for up to 25 seconds
const NAME = /^[a-z][a-z-]{0,40}$/;

class Sounds {
  /** play(name, id) plays a sound in the hidden page. Without a name it stops. */
  constructor(door, play) {
    Object.assign(this, { door, play });
    this.running = false;
  }

  async start() {
    if (this.running) return;
    this.running = true;
    let after = 0;
    while (this.running) {
      try {
        const { id, sound } = await this.door.getJson(`/api/speaker?after=${after}`, HELD_MS);
        if (id !== after) {
          after = id;
          this.play(typeof sound === "string" && NAME.test(sound) ? sound : null, id);
        }
      } catch {
        await new Promise((resolve) => { setTimeout(resolve, RETRY_MS); }); // the engine is starting
      }
    }
  }

  stop() {
    this.running = false;
  }

  /** The page says that a sound ended. */
  ended(id, problem) {
    this.door.postJson("/api/speaker/done", { id, problem: problem ?? null }).catch(() => {});
  }
}

module.exports = { Sounds };
