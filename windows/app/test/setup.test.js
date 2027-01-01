"use strict";
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const { EngineLost, RESTART, Setup, UNPACK, WSL } = require("../src/setup");
const { Settings } = require("../src/settings");

const MSI = Buffer.from("a pretend installer");
WSL.sha256 = crypto.createHash("sha256").update(MSI).digest("hex");

const HERE = process.cwd();
const DRIVES = ["C:", "E:", "G:"].map((name) => ({ name, free: name === "C:" ? 46e9 : 130e9 }));
const OLD_DISK = "G:\\Secure-Home\\Engine\\ext4.vhdx";
const NO_DISK = `Failed to attach disk '${OLD_DISK}' to WSL2: The system cannot find the path specified.\nError code: Wsl/Service/CreateInstance/MountDisk/HCS/ERROR_PATH_NOT_FOUND`;

function prepare(t, { installed = true, feature = true, hypervisor = true, engine = false, version = null, elevate = 0, imported = { code: 0, output: "" }, data = MSI, uptime = 1000, files = null, removed = 0 } = {}) {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "setup-"));
  t.after(() => fs.rmSync(base, { recursive: true }));
  fs.writeFileSync(path.join(base, "engine-version.txt"), "two\n");
  fs.writeFileSync(path.join(base, "payload.tar.gz"), "payload");
  const did = [];
  const state = { version, engine };
  const parts = {
    look: async () => ({ feature, hypervisor, drives: DRIVES }),
    ...(files && { exists: (file) => files.includes(file) }),
    elevate: async (file) => { did.push(file === "none" ? "elevate" : `elevate ${fs.readFileSync(file)}`); return elevate; },
    fetch: async () => new Response(data, { headers: { "content-length": String(data.length) } }),
    uptime: () => uptime,
    wsl: {
      installed: async () => installed,
      hasEngine: async () => state.engine,
      remove: async () => { did.push("remove"); state.engine = false; state.version = null; return { code: removed, output: "" }; },
      importEngine: async () => { did.push("import"); return imported; },
      inside: (...command) => command,
      run: async (command, { input }) => {
        if (command[0] === "/bin/cat" && files && state.engine) return { code: 4294967295, output: NO_DISK };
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
  const warned = prepare(t, { engine: true, version: "wsl: A localhost proxy configuration was detected\ntwo" });
  await warned.setup.run(() => {});
  assert.deepEqual(warned.did, []);
  const older = prepare(t, { engine: true, version: "one" });
  await older.setup.run(() => {});
  assert.deepEqual(older.did, ["unpack"]);
});

test("starts an import over that a power cut ended", async (t) => {
  const { setup, settings, did, base } = prepare(t, { engine: true });
  settings.save({ importing: true });
  settings.save({ engineFolder: base });
  fs.writeFileSync(path.join(base, "ext4.vhdx"), "half");
  assert.equal(await setup.run(() => {}), "ready");
  assert.deepEqual(did, ["remove", "import", "unpack"]);
  assert.equal(fs.existsSync(path.join(base, "ext4.vhdx")), false);
  assert.equal(settings.values.importing, false);
});

test("never removes an engine that was imported completely", async (t) => {
  const { setup, did } = prepare(t, { engine: true });
  await setup.run(() => {});
  assert.deepEqual(did, ["unpack"]);
});

function lost(t, files, more = {}) {
  const pc = prepare(t, { engine: true, files, ...more });
  pc.settings.save({ setUp: true, storage: "E:\\Secure-Home", engineFolder: "G:\\Secure-Home\\Engine" });
  // The new folder is a Windows path, which would end up as an odd name in this folder here.
  process.chdir(pc.base);
  t.after(() => process.chdir(HERE));
  return pc;
}

test("says so when the engine's disk is gone, and changes nothing before a yes", async (t) => {
  const { setup, settings, did } = lost(t, ["G:\\", "E:\\"]);
  await assert.rejects(setup.run(() => {}), (error) => error instanceof EngineLost && error.message.includes(OLD_DISK));
  assert.deepEqual(did, []);
  assert.equal(await setup.run(() => {}, { replace: true }), "ready");
  assert.deepEqual(did, ["remove", "import", "unpack"]);
  assert.equal(settings.values.engineFolder, "G:\\Secure-Home-Engine");
  assert.equal(settings.values.storage, "E:\\Secure-Home");
});

test("never removes an engine whose disk exists or may exist", async (t) => {
  const whole = { replace: true };
  const away = lost(t, ["E:\\"]);
  await assert.rejects(away.setup.run(() => {}, whole), (error) => !(error instanceof EngineLost) && /Drive G: is not there/.test(error.message));
  const moved = lost(t, ["E:\\", "G:\\", "E:\\Secure-Home\\Engine\\ext4.vhdx"]);
  await assert.rejects(moved.setup.run(() => {}, whole), /is now at E:/);
  const there = lost(t, ["G:\\", OLD_DISK]);
  await there.setup.run(() => {}, whole);
  for (const { did } of [away, moved, there]) assert.equal(did.includes("remove"), false);
});

test("stops when Windows can't forget the old engine", async (t) => {
  const { setup, settings, did } = lost(t, ["G:\\"], { removed: 1 });
  await assert.rejects(setup.run(() => {}, { replace: true }), /could not remove/);
  assert.deepEqual(did, ["remove"]);
  assert.equal(settings.values.engineFolder, "G:\\Secure-Home\\Engine");
});

test("leaves a note in the engine's folder", async (t) => {
  const { setup, base } = prepare(t);
  await setup.run(() => {});
  assert.match(fs.readFileSync(path.join(base, "engine", "DO NOT DELETE THIS FOLDER.txt"), "utf8"), /camera list/);
});

test("a program that was unpacked only halfway is not taken for complete", { skip: process.platform === "win32" }, (t) => {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "unpack-"));
  t.after(() => fs.rmSync(base, { recursive: true }));
  const [line] = UNPACK.split("\n").filter((one) => one.startsWith("tar "));
  fs.mkdirSync(path.join(base, "from/usr/lib/secure-home"), { recursive: true });
  fs.mkdirSync(path.join(base, "to"));
  for (const name of ["version", "link"]) fs.writeFileSync(path.join(base, "from/usr/lib/secure-home", name), "new");
  const { status } = spawnSync("sh", ["-c", `tar -cz -C from ./usr | ${line.replace("-C /", "-C to")}`], { cwd: base });
  assert.equal(status, 0);
  assert.deepEqual(fs.readdirSync(path.join(base, "to/usr/lib/secure-home")), ["link"]);
});
