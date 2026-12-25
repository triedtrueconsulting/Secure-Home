"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const { RESTART, Setup, WSL } = require("../src/setup");
const { Settings } = require("../src/settings");

const MSI = Buffer.from("a pretend installer");
WSL.sha256 = crypto.createHash("sha256").update(MSI).digest("hex");

function prepare(t, { installed = true, feature = true, hypervisor = true, engine = false, version = null, elevate = 0, imported = { code: 0, output: "" }, data = MSI, uptime = 1000 } = {}) {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "setup-"));
  t.after(() => fs.rmSync(base, { recursive: true }));
  fs.writeFileSync(path.join(base, "engine-version.txt"), "two\n");
  fs.writeFileSync(path.join(base, "payload.tar.gz"), "payload");
  const did = [];
  const state = { version };
  const parts = {
    look: async () => ({ feature, hypervisor }),
    elevate: async (file) => { did.push(file === "none" ? "elevate" : `elevate ${fs.readFileSync(file)}`); return elevate; },
    fetch: async () => new Response(data, { headers: { "content-length": String(data.length) } }),
    uptime: () => uptime,
    wsl: {
      installed: async () => installed,
      hasEngine: async () => engine,
      importEngine: async () => { did.push("import"); return imported; },
      inside: (...command) => command,
      run: async (command, { input }) => {
        if (command[0] === "/bin/cat") return state.version ? { code: 0, output: state.version } : { code: 1, output: "No such file" };
        for await (const _chunk of input);
        did.push("unpack");
        return { code: 0, output: "" };
      },
    },
  };
  const settings = new Settings(base);
  const setup = new Setup({ parts, settings, resources: base, temporary: base, local: base, log: () => {} });
  return { setup, settings, did, base };
}

test("installs everything on a new PC", async (t) => {
  const { setup, settings, did, base } = prepare(t, { installed: false, feature: false, hypervisor: false });
  const said = [];
  assert.equal(await setup.run((step) => said.push(step)), "ready");
  assert.deepEqual(did, [`elevate ${MSI}`, "import", "unpack"]);
  assert.equal(settings.values.setUp, true);
  assert.deepEqual([...new Set(said)], ["windows", "download", "permission", "engine", "program"]);
  assert.equal(fs.readdirSync(base).flatMap((name) => (name.startsWith("secure-home-") ? fs.readdirSync(path.join(base, name)) : [])).length, 0);
});

test("asks for a restart and goes on after it", async (t) => {
  const { setup, settings, did } = prepare(t, { feature: false, hypervisor: false, elevate: RESTART });
  assert.equal(await setup.run(() => {}), "restart");
  assert.deepEqual(did, ["elevate"]);
  assert.equal(settings.values.setUp, false);
});

test("says so when virtualization is still off after the restart", async (t) => {
  const { setup, settings } = prepare(t, { hypervisor: false, uptime: 60 });
  settings.save({ restartAskedAt: Date.now() - 3_600_000 });
  await assert.rejects(setup.run(() => {}), /virtualization is turned off/);
});

test("refuses a damaged download", async (t) => {
  const { setup, did } = prepare(t, { installed: false, data: Buffer.from("something else") });
  await assert.rejects(setup.run(() => {}), /damaged/);
  assert.deepEqual(did, []);
});

test("explains a no and a failed import", async (t) => {
  await assert.rejects(prepare(t, { feature: false, elevate: 1223 }).setup.run(() => {}), /the answer was no/);
  await assert.rejects(prepare(t, { imported: { code: 1, output: "Error 0x80370102" } }).setup.run(() => {}), /virtualization/);
  await assert.rejects(prepare(t, { imported: { code: 1, output: "disk is full" } }).setup.run(() => {}), /disk is full/);
});

test("changes nothing when it is up to date, and replaces an older program", async (t) => {
  const current = prepare(t, { engine: true, version: "two" });
  await current.setup.run(() => {});
  assert.deepEqual(current.did, []);
  const older = prepare(t, { engine: true, version: "one" });
  await older.setup.run(() => {});
  assert.deepEqual(older.did, ["unpack"]);
});
