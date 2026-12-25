"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");

const { Sounds } = require("../src/sounds");

test("plays what the engine asks for, and says when it ended", async () => {
  const orders = [{ id: 0, sound: null }, { id: 7, sound: "boing" }, { id: 7, sound: "boing" }, { id: 8, sound: null }, { id: 9, sound: "../secret" }];
  const asked = [];
  const posted = [];
  const played = [];
  const door = {
    async getJson(path) {
      asked.push(path);
      if (orders.length === 1) sounds.stop();
      return orders.shift();
    },
    async postJson(path, body) { posted.push([path, body]); },
  };
  const sounds = new Sounds(door, (name, id) => {
    played.push([name, id]);
    if (name) sounds.ended(id);
  });
  await sounds.start();
  assert.deepEqual(played, [["boing", 7], [null, 8], [null, 9]]);
  assert.deepEqual(posted, [["/api/speaker/done", { id: 7, problem: null }]]);
  assert.deepEqual(asked.slice(0, 3), ["/api/speaker?after=0", "/api/speaker?after=0", "/api/speaker?after=7"]);
});
