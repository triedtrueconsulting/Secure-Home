"use strict";
// What only Windows can see: the PC's network, drives and whether it can run the engine.

const { execFile } = require("node:child_process");
const os = require("node:os");
const path = require("node:path");

const POWERSHELL = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"];
const OLDEST_BUILD = 19044; // Windows 10 21H2
const MEMORY_GB = 8;
const CORES = 4;
// Adapters that programs make up. Cameras are never on them.
const MADE_UP = /vethernet|virtual|vmware|hyper-v|wsl|docker|loopback|tailscale|wireguard|zerotier|vpn|tap-|tun/i;

const isPrivate = (address) => /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(address);

/** The PC's own addresses on real, private networks, the likeliest one for cameras first. */
function lanAddresses(interfaces = os.networkInterfaces()) {
  const found = [];
  for (const [name, entries] of Object.entries(interfaces)) {
    if (MADE_UP.test(name)) continue;
    for (const { address, family, internal } of entries) {
      if ((family === "IPv4" || family === 4) && !internal && isPrivate(address)) found.push(address);
    }
  }
  const rank = (address) => (address.startsWith("192.168.") ? 0 : address.startsWith("10.") ? 1 : 2);
  return found.sort((a, b) => rank(a) - rank(b));
}

/** The PC's address in the owner's own Tailscale network, for the phone away from home. */
function awayAddress(interfaces = os.networkInterfaces()) {
  // Some internet providers use the same range of addresses, so the name counts too.
  const entries = Object.entries(interfaces).filter(([name]) => /^tailscale/i.test(name)).flatMap(([, found]) => found);
  return entries.find(({ address }) => /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(address))?.address ?? null;
}

/** The 254 addresses around each of the PC's own, which is what a home router uses. */
const networks = (addresses) => [...new Set(addresses.map((address) => address.replace(/\.\d+$/, ".0/24")))].slice(0, 4);

function runScript(file, args = [], timeout = 120_000) {
  return new Promise((resolve, reject) => {
    execFile("powershell.exe", [...POWERSHELL, file, ...args], { windowsHide: true, timeout }, (error, stdout) => {
      if (error && typeof error.code !== "number") reject(error);
      else resolve({ code: error?.code ?? 0, stdout });
    });
  });
}

/** Whether setup/signin.ps1 made Windows sign in by itself. */
function signsInForUs() {
  return new Promise((resolve) => {
    execFile("reg.exe", ["query", "HKLM\\SOFTWARE\\Secure Home"], { windowsHide: true, timeout: 10_000 }, (error) => resolve(!error));
  });
}

/** What to tell the owner after setup/signin.ps1, or nothing if it worked. */
function signInProblem(code) {
  if (code === 0) return "";
  if (code === 1223) return "Nothing was changed.";
  if (code === 20) return "Windows did not accept that password. Use the password of your Windows account, not the PIN.";
  return "Windows could not be changed. Save a report on this page.";
}

async function look(folder) {
  const { code, stdout } = await runScript(path.join(folder, "check.ps1"));
  if (code) throw new Error("Windows did not answer the questions about this PC");
  return JSON.parse(stdout);
}

/** Everything that stops the engine from running here, in words the owner can act on. */
function problems(pc) {
  const found = [];
  if (pc.build < OLDEST_BUILD) {
    found.push("This Windows is too old. Open Settings, Update & Security, and install the updates until it says version 22H2.");
  }
  if (!pc.x64) found.push("This PC does not have a 64-bit Intel or AMD processor.");
  if (!pc.avx2) found.push(`The processor (${pc.processor}) has no AVX2, which the AI needs.`);
  if (!pc.virtualization) {
    found.push("Virtualization is turned off in this PC's BIOS. Restart the PC, open the BIOS (often with F2, F10 or Del), and turn on Intel VT-x, Intel Virtualization Technology or AMD SVM. Then open this app again.");
  }
  if (pc.memory < MEMORY_GB * 0.9e9) found.push(`This PC has ${Math.round(pc.memory / 1e9)} GB of memory. It needs at least ${MEMORY_GB} GB.`);
  if (!pc.drives.length) found.push("No built-in drive with the NTFS format was found.");
  return found;
}

/** What works, but not well. */
function warnings(pc) {
  const found = [];
  if (pc.cores < CORES) found.push(`The processor has ${pc.cores} cores. With fewer than ${CORES}, the AI skips pictures when several cameras are busy.`);
  if (pc.memory < 15e9) found.push("With less than 16 GB of memory, leave the description of vehicles turned off.");
  return found;
}

module.exports = { awayAddress, lanAddresses, look, networks, problems, runScript, signInProblem, signsInForUs, warnings };
