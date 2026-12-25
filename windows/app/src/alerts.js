"use strict";
// Decides when the PC should call for attention. The engine decides what is worth an alert.

const POLL_MS = 2000;
// The screen and the message are asked for separately, moments apart.
const SAME_MS = 8000;

class Alerts {
  /** raise({ title, text, urgent }) shows it. */
  constructor(door, raise, seen = () => {}) {
    Object.assign(this, { door, raise, seen });
    this.wake = null;
    this.newest = null;
    this.raisedAt = 0;
  }

  start() {
    this.stop();
    const poll = async () => {
      try {
        this.look(await this.door.getJson("/api/status"), Date.now());
      } catch {
        // The engine is starting. Its own page says so.
      }
      if (this.timer !== null) this.timer = setTimeout(poll, POLL_MS);
    };
    this.timer = setTimeout(poll, 0);
  }

  stop() {
    clearTimeout(this.timer);
    this.timer = null;
  }

  look(status, now) {
    this.seen(status);
    const alert = status.newest_alert;
    const first = this.wake === null;
    const woken = status.wake > this.wake;
    const told = alert && alert.id > (this.newest ?? 0);
    this.wake = status.wake;
    this.newest = Math.max(alert?.id ?? 0, this.newest ?? 0);
    // What happened before this program was opened is on the Watch page.
    if (first || status.silent || !(woken || told)) return;
    if (!told && now - this.raisedAt < SAME_MS) return;
    const repeated = now - this.raisedAt < SAME_MS;
    this.raisedAt = now;
    this.raise({
      title: told ? alert.title : "Secure Home noticed something",
      text: told ? alert.text : "Look at the cameras. Do not go out.",
      urgent: Boolean(told && alert.urgent),
      repeated,
    });
  }
}

module.exports = { Alerts };
