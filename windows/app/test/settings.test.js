"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const host = require("../src/host");
const { Settings, engineFolder, newEngineFolder, storageProblem, suggestStorage } = require("../src/settings");
const { goodVersion } = require("../src/wsl");

const DRIVES = [{ name: "C:", free: 100e9 }, { name: "D:", free: 900e9 }];
const PC = { build: 19045, x64: true, avx2: true, virtualization: true, memory: 17e9, cores: 8, processor: "Test", drives: DRIVES };

test("suggests the drive with the most space and leaves room", () => {
  assert.deepEqual(suggestStorage(DRIVES), { drive: "D:", maxGb: 688 });
  assert.equal(suggestStorage([]), null);
});

test("says why a storage choice can't be used", () => {
  assert.equal(storageProblem(DRIVES, "D:", 860), null);
  assert.match(storageProblem(DRIVES, "D:", 861), /at most 860 GB/);
  assert.equal(storageProblem(DRIVES, "D:", 900, 50), null);
  assert.match(storageProblem(DRIVES, "E:", 100), /Choose a drive/);
  assert.match(storageProblem(DRIVES, "D:", 5), /at least 20 GB/);
  assert.match(storageProblem(DRIVES, "D:", NaN), /at least 20 GB/);
});

test("names folders the way the engine sees them", () => {
  assert.equal(engineFolder("D:\\Secure-Home\\Recordings"), "/mnt/d/Secure-Home/Recordings");
});

test("keeps settings and survives a damaged file", () => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "settings-"));
  new Settings(folder).save({ maxGb: 300 });
  assert.equal(new Settings(folder).values.maxGb, 300);
  assert.equal(new Settings(folder).values.sound, true);
  fs.writeFileSync(path.join(folder, "settings.json"), "{ half");
  assert.equal(new Settings(folder).values.maxGb, null);
  fs.rmSync(folder, { recursive: true });
});

test("explains how asking Windows to sign in by itself ended", () => {
  assert.equal(host.signInProblem(0), "");
  assert.match(host.signInProblem(1223), /Nothing was changed/);
  assert.match(host.signInProblem(20), /not the PIN/);
  assert.match(host.signInProblem(1), /could not be changed/);
});

test("finds the PC's address in Tailscale, and no other provider's", () => {
  const entry = (address, family = "IPv4") => ({ address, family, internal: false });
  const tailscale = [entry("fd7a:115c:a1e0::1", "IPv6"), entry("100.101.102.103")];
  assert.equal(host.awayAddress({ Ethernet: [entry("100.64.0.3")], Tailscale: tailscale }), "100.101.102.103");
  assert.equal(host.awayAddress({ Ethernet: [entry("100.64.0.3")] }), null);
  assert.equal(host.awayAddress({ Tailscale: [entry("169.254.3.4")] }), null);
});

test("finds the PC's home network and skips made-up adapters", () => {
  const entry = (address, internal = false) => [{ address, family: "IPv4", internal }];
  const addresses = host.lanAddresses({
    "vEthernet (WSL)": entry("172.20.0.1"),
    "NordVPN": entry("10.5.0.2"),
    "Loopback Pseudo-Interface 1": entry("127.0.0.1", true),
    "Ethernet 2": entry("10.0.0.5"),
    "Wi-Fi": entry("192.168.1.20"),
    "Mobile": entry("100.64.0.3"),
  });
  assert.deepEqual(addresses, ["192.168.1.20", "10.0.0.5"]);
  assert.deepEqual(host.networks(addresses), ["192.168.1.0/24", "10.0.0.0/24"]);
});

test("explains what a PC is missing", () => {
  assert.deepEqual(host.problems(PC), []);
  assert.deepEqual(host.warnings(PC), []);
  assert.match(host.problems({ ...PC, build: 18363 })[0], /too old/);
  assert.match(host.problems({ ...PC, avx2: false })[0], /AVX2/);
  assert.match(host.problems({ ...PC, virtualization: false })[0], /BIOS/);
  assert.match(host.problems({ ...PC, memory: 4e9 })[0], /at least 8 GB/);
  assert.equal(host.problems({ ...PC, drives: [] }).length, 1);
  assert.equal(host.warnings({ ...PC, cores: 2, memory: 8e9 }).length, 2);
});

test("knows which WSL can run the engine", () => {
  assert.equal(goodVersion({ code: 0, output: "WSL version: 2.6.3.0" }), true);
  assert.equal(goodVersion({ code: 0, output: "WSL-Version: 1.2.5.0" }), false);
  assert.equal(goodVersion({ code: 1, output: "Invalid command line option: --version" }), false);
});

test("the engine gets a folder of its own, outside the recordings", () => {
  const LOCAL = "C:\\Users\\me\\AppData\\Local\\Secure Home";
  const drives = (c, e, g) => [{ name: "C:", free: c * 1e9 }, { name: "E:", free: e * 1e9 }, { name: "G:", free: g * 1e9 }];
  assert.equal(newEngineFolder(drives(200, 90, 90), LOCAL, ["E:"]), `${LOCAL}\\engine`);
  assert.equal(newEngineFolder(drives(46, 132, 163), LOCAL, ["G:\\Secure-Home\\Engine", "E:\\Secure-Home"]), "G:\\Secure-Home-Engine");
  assert.equal(newEngineFolder(drives(46, 132, 20), LOCAL, ["G:\\Secure-Home\\Engine", "E:\\Secure-Home"]), "E:\\Secure-Home-Engine");
  assert.equal(newEngineFolder(drives(46, 50, 50), LOCAL, ["E:"]), "E:\\Secure-Home-Engine");
});
