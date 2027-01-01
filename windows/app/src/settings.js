"use strict";
// What the owner chose in the app. Camera settings are kept by the engine.

const fs = require("node:fs");
const path = require("node:path");

const GB = 1e9;
// Windows itself needs room for updates and its own files.
const KEEP_FREE_GB = 40;
const SMALLEST_GB = 20;
const ENGINE_ROOM_GB = 60;
const DEFAULTS = {
  setUp: false,
  storage: null, // such as D:\Secure-Home
  maxGb: null,
  engineFolder: null,
  importing: false,
  wifiBorrowed: null, // the PC's own Wi-Fi, while a camera is set up over it
  startWithWindows: true,
  openOnAlert: true,
  sound: true,
  fullScreen: false,
  // The owner chose Quit, so Windows must not open the app again by itself.
  stopped: false,
};

class Settings {
  constructor(folder) {
    this.file = path.join(folder, "settings.json");
    try {
      this.values = { ...DEFAULTS, ...JSON.parse(fs.readFileSync(this.file, "utf8")) };
    } catch {
      this.values = { ...DEFAULTS };
    }
  }

  save(changes) {
    this.values = { ...this.values, ...changes };
    // Replaced in one step, so a power cut never leaves half of it.
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    fs.writeFileSync(`${this.file}.tmp`, JSON.stringify(this.values, null, 2));
    fs.renameSync(`${this.file}.tmp`, this.file);
  }
}

/** The drive with the most space, and how much of it to use. */
function suggestStorage(drives) {
  const best = [...drives].sort((a, b) => b.free - a.free)[0];
  if (!best) return null;
  return { drive: best.name, maxGb: suggestSize(best) };
}

const largestSize = (drive) => Math.max(Math.floor(drive.free / GB) - KEEP_FREE_GB, 0);
const suggestSize = (drive) => Math.floor(largestSize(drive) * 0.8);

/** How the engine sees a folder of this PC: D:\Secure-Home is /mnt/d/Secure-Home. */
function engineFolder(folder) {
  const [, letter, rest] = /^([A-Za-z]):\\(.*)$/.exec(folder);
  return `/mnt/${letter.toLowerCase()}/${rest.replaceAll("\\", "/")}`;
}

/** Why a choice can't be used, or null. used is what the recordings there take already. */
function storageProblem(drives, driveName, maxGb, used = 0) {
  const drive = drives.find(({ name }) => name === driveName);
  if (!drive) return "Choose a drive that is built into this PC";
  if (!Number.isInteger(maxGb) || maxGb < SMALLEST_GB) return `Allow at least ${SMALLEST_GB} GB`;
  const most = largestSize(drive) + Math.floor(used);
  if (maxGb > most) return `There is room for at most ${most} GB on ${driveName}. ${KEEP_FREE_GB} GB stay free for Windows`;
  return null;
}

/**
 * Where a new engine goes. It is about 25 GB with Frigate, and quickest on the drive Windows is
 * on. wanted: paths on the drives to try next. Never inside the folder for recordings, which
 * people delete after moving those to another drive.
 */
function newEngineFolder(drives, local, wanted) {
  const roomy = (name) => drives.some((drive) => drive.name.toUpperCase() === name.toUpperCase() && drive.free > ENGINE_ROOM_GB * GB);
  if (roomy(local.slice(0, 2))) return path.win32.join(local, "engine");
  const names = wanted.filter(Boolean).map((one) => one.slice(0, 2));
  return `${names.find(roomy) ?? names.at(-1)}\\Secure-Home-Engine`;
}

module.exports = { KEEP_FREE_GB, SMALLEST_GB, Settings, engineFolder, largestSize, newEngineFolder, storageProblem, suggestSize, suggestStorage };
