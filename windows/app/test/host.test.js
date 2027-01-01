"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");

const { routerAnswers } = require("../src/host");

const TABLE = `
Aktive Routen:
          0.0.0.0          0.0.0.0      192.168.7.3    192.168.7.20     25
          0.0.0.0          0.0.0.0        10.8.0.1        10.8.0.2      5
`;
const parts = (up, pinged = []) => {
  const asked = [];
  return {
    asked,
    routes: async () => TABLE,
    answers: async (host, port) => { asked.push(host); return up.includes(`${host}:${port}`); },
    ping: async (host) => pinged.includes(host),
  };
};

test("knows from the router whether the PC's own network works", async () => {
  const there = parts(["192.168.7.3:80"]);
  assert.equal(await routerAnswers(["192.168.7.20"], there), true);
  assert.ok(!there.asked.includes("10.8.0.1")); // a VPN says nothing about it
  assert.equal(await routerAnswers(["192.168.7.20"], parts([])), false);
  assert.equal(await routerAnswers(["192.168.7.20"], parts([], ["192.168.7.3"])), true);
  assert.equal(await routerAnswers([], there), false);
});

test("tries the usual addresses of a router without internet", async () => {
  const there = { ...parts(["192.168.7.1:443"]), routes: async () => "" };
  assert.equal(await routerAnswers(["192.168.7.20"], there), true);
});
