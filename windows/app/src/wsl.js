"use strict";
// Runs Windows' own Linux layer, WSL 2, which the engine lives in.

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const NAME = "SecureHome";
// Without this, wsl.exe writes its own messages in another encoding.
const OPTIONS = { windowsHide: true, env: { ...process.env, WSL_UTF8: "1" } };
const OLDEST = [2, 0];
// Where Microsoft's package puts it. The wsl.exe that came with Windows 10 may not know
// about the package before Windows has all its updates.
const PACKAGE = path.join(process.env.ProgramW6432 ?? "C:\\Program Files", "WSL", "wsl.exe");

const program = () => (fs.existsSync(PACKAGE) ? PACKAGE : "wsl.exe");

/** Run wsl.exe to its end. input can be a stream. Never throws for an exit code. */
function run(args, { input = null, timeout = 0, command = program() } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, OPTIONS);
    let output = "";
    let timer = null;
    const add = (chunk) => { output = (output + chunk).slice(-20_000); };
    child.stdout.setEncoding("utf8").on("data", add);
    child.stderr.setEncoding("utf8").on("data", add);
    child.on("error", reject);
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code, output: output.replaceAll("\0", "").trim() });
    });
    if (timeout) timer = setTimeout(() => child.kill(), timeout);
    child.stdin.on("error", () => {}); // it ended before reading everything
    if (input) input.pipe(child.stdin);
    else child.stdin.end();
  });
}

const inside = (...command) => ["--distribution", NAME, "--user", "root", "--cd", "/", "--exec", ...command];

/** Whether the version of WSL that Microsoft still updates is there. The one that came with Windows 10 can't run the engine. */
function goodVersion({ code, output }) {
  const found = /(\d+)\.(\d+)\.\d+/.exec(output);
  if (code !== 0 || !found) return false;
  const [major, minor] = found.slice(1).map(Number);
  return major > OLDEST[0] || (major === OLDEST[0] && minor >= OLDEST[1]);
}

async function installed() {
  try {
    return goodVersion(await run(["--version"], { timeout: 30_000 }));
  } catch {
    return false; // there is no wsl.exe
  }
}

async function hasEngine() {
  const { code, output } = await run(["--list", "--quiet"], { timeout: 60_000 });
  return code === 0 && output.split(/\r?\n/).some((line) => line.trim() === NAME);
}

const importEngine = (folder, file) => run(["--import", NAME, folder, file, "--version", "2"]);
const stop = () => run(["--terminate", NAME], { timeout: 60_000 });
const remove = () => run(["--unregister", NAME], { timeout: 300_000 });
const link = () => spawn(program(), inside("/usr/lib/secure-home/link"), OPTIONS);
const pipe = () => spawn(program(), inside("/usr/lib/secure-home/pipe"), OPTIONS);

module.exports = { NAME, goodVersion, hasEngine, importEngine, inside, installed, link, pipe, remove, run, stop };
