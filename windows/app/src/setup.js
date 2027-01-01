"use strict";
// Prepares the PC. Each step first looks whether it is still needed, so setup can go on
// after a restart or a failure, and does nothing on a PC that is ready.

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { Readable, Transform } = require("node:stream");
const { pipeline } = require("node:stream/promises");

const { problems, warnings } = require("./host");
const { newEngineFolder } = require("./settings");

// Microsoft's own package. This version is known to work on Windows 10, and some later
// ones did not start there: https://github.com/microsoft/WSL/issues/40696
const WSL = {
  url: "https://github.com/microsoft/WSL/releases/download/2.6.3/wsl.2.6.3.0.x64.msi",
  sha256: "562c79aba6ce9b6e9170f069d31e3717f10d76dd8bfbee39b07eae0ca4a02ca0",
};
const RESTART = 3010;
const DECLINED = 1223;
const NO_VIRTUALIZATION = "Windows can't start the engine, because virtualization is turned off. Turn on Intel VT-x or AMD SVM in the PC's BIOS, then try again.";
// What wsl.exe says in every language when the engine's disk file is not where it was
const NO_DISK = /ERROR_(PATH|FILE)_NOT_FOUND/;
const DISK = "ext4.vhdx";
const NOTE = "DO NOT DELETE THIS FOLDER.txt";
const NOTE_TEXT = [
  "Secure Home runs from this folder.",
  "It holds your camera list, connected phones, alert settings and cases.",
  "If you delete it, Secure Home stops and has to be set up again.",
  "To move recordings to another drive, use Storage and app settings in Secure Home. This folder stays here.",
  "",
].join("\r\n");
const REASONS = {
  [DECLINED]: "Windows asked for permission and the answer was no. Try again and choose Yes.",
  10: "Windows could not turn on Virtual Machine Platform and Windows Subsystem for Linux. Install all Windows updates, restart the PC and try again.",
  11: "The download from Microsoft was damaged. Try again.",
  12: "Microsoft's Linux package could not be installed. Install all Windows updates, restart the PC and try again.",
};
const UNPACK = `
set -e
seconds=0
until systemctl list-units >/dev/null 2>&1 || [ $seconds -ge 90 ]; do sleep 1; seconds=$((seconds + 1)); done
systemctl stop secure-home.target 'secure-home-*' 2>/dev/null || true
before=$(cat /etc/docker/daemon.json 2>/dev/null || true)
rm -rf /usr/lib/secure-home /opt/secure-home
# The version comes last: a power cut halfway must not leave something that looks complete.
tar -xzf - -C / --exclude=./usr/lib/secure-home/version
sync
systemd-tmpfiles --create /etc/tmpfiles.d/secure-home.conf
systemctl daemon-reload
systemctl restart systemd-modules-load.service || true
systemctl reset-failed || true
if [ "$before" != "$(cat /etc/docker/daemon.json)" ]; then systemctl restart docker.service; fi
# Restarting the service would also clear Docker's own rules.
nft -f /etc/nftables.conf
systemctl enable secure-home.target
systemctl --no-block start secure-home.target
echo "$1" >/usr/lib/secure-home/version
sync
`;

class SetupError extends Error {}

/** The engine's disk file is gone. Setting it up again takes a yes, because the file may be in the Recycle Bin. */
class EngineLost extends SetupError {}

class Setup {
  /** parts: { wsl, look, elevate, fetch, uptime, exists }, so that tests can stand in for Windows. */
  constructor({ parts, settings, resources, temporary, local, log }) {
    Object.assign(this, { parts: { exists: fs.existsSync, ...parts }, settings, resources, temporary, local, log });
    this.version = fs.readFileSync(path.join(resources, "engine-version.txt"), "utf8").trim();
  }

  /** What the first page shows. */
  async inspect() {
    const pc = await this.parts.look();
    return { pc, problems: problems(pc), warnings: warnings(pc) };
  }

  /**
   * Runs what is left. say(step, percent) reports progress. Returns "ready" or "restart".
   * With replace, an engine whose disk file is gone is set up again. Otherwise that is an EngineLost.
   */
  async run(say, { replace = false } = {}) {
    if (await this.#prepareWindows(say) === "restart") return "restart";
    say("engine");
    await this.#clearHalfImport();
    let known = null;
    if (await this.parts.wsl.hasEngine()) {
      known = await this.#askVersion();
      if (await this.#isLost(known)) {
        if (!replace) throw new EngineLost(this.#lostText());
        await this.#forgetEngine();
        known = null;
      }
    }
    if (!known) await this.#importEngine();
    say("program");
    await this.#updateProgram(known);
    this.#leaveNote();
    this.settings.save({ setUp: true });
    return "ready";
  }

  async #prepareWindows(say) {
    say("windows");
    const pc = await this.parts.look();
    const installed = await this.parts.wsl.installed();
    if (installed && pc.feature && pc.hypervisor) return "done";
    if (installed && pc.feature && this.#restartedSinceAsked()) {
      // Everything is turned on and it still doesn't run, so another restart won't help.
      throw new SetupError(NO_VIRTUALIZATION);
    }
    let file = "none";
    if (!installed) {
      say("download", 0);
      file = await this.#downloadWsl((percent) => say("download", percent));
    }
    say("permission");
    const code = await this.parts.elevate(file, WSL.sha256);
    this.log(`Preparing Windows ended with ${code}`);
    if (file !== "none") fs.rmSync(file, { force: true });
    if (code === RESTART) {
      this.settings.save({ restartAskedAt: Date.now() });
      return "restart";
    }
    if (code !== 0) throw new SetupError(REASONS[code] ?? `Windows could not be prepared (${code}).`);
    return "done";
  }

  #restartedSinceAsked() {
    const asked = this.settings.values.restartAskedAt;
    return Boolean(asked) && Date.now() - this.parts.uptime() * 1000 > asked;
  }

  async #downloadWsl(report) {
    const folder = fs.mkdtempSync(path.join(this.temporary, "secure-home-"));
    const file = path.join(folder, "wsl.msi");
    const hash = crypto.createHash("sha256");
    try {
      const answer = await this.parts.fetch(WSL.url);
      if (!answer.ok) throw new Error(`the server answered ${answer.status}`);
      const total = Number(answer.headers.get("content-length"));
      let done = 0;
      const count = new Transform({
        transform(chunk, _encoding, next) {
          hash.update(chunk);
          done += chunk.length;
          if (total) report(Math.floor((100 * done) / total));
          next(null, chunk);
        },
      });
      await pipeline(Readable.fromWeb(answer.body), count, fs.createWriteStream(file));
    } catch (error) {
      this.log(`Download failed: ${error.message}`);
      throw new SetupError("The download from Microsoft did not finish. Check the internet connection and try again.");
    }
    if (hash.digest("hex") !== WSL.sha256) throw new SetupError(REASONS[11]);
    return file;
  }

  /** After a power cut during the import, what is there can't start and is in the way. */
  async #clearHalfImport() {
    if (!this.settings.values.importing) return;
    this.log("The last import did not finish, starting it again");
    if (await this.parts.wsl.hasEngine()) await this.parts.wsl.remove();
    fs.rmSync(path.join(this.#engineFolder(), DISK), { force: true });
    this.settings.save({ importing: false });
  }

  #engineFolder() {
    return this.settings.values.engineFolder ?? path.join(this.local, "engine");
  }

  #askVersion() {
    const { wsl } = this.parts;
    return wsl.run(wsl.inside("/bin/cat", "/usr/lib/secure-home/version"), { timeout: 180_000 });
  }

  /** Whether the engine's disk file is really gone, and not only on a drive that is away or has another letter. */
  async #isLost({ code, output }) {
    if (code === 0 || !NO_DISK.test(output)) return false;
    const ours = path.win32.join(this.#engineFolder(), DISK);
    const named = /[a-z]:\\[^'"\r\n]*?ext4\.vhdx/i.exec(output)?.[0];
    for (const file of new Set([named ?? ours, ours])) {
      const { root } = path.win32.parse(file);
      if (!this.parts.exists(root)) {
        throw new SetupError(`Drive ${root.slice(0, 2)} is not there, and Secure Home's engine is on it. Connect or unlock the drive, then try again. Nothing was changed.`);
      }
      if (this.parts.exists(file)) return false; // it is there, so something else is wrong
      const { drives = [] } = await this.parts.look();
      const moved = drives.map(({ name }) => `${name}\\${file.slice(root.length)}`).find((one) => this.parts.exists(one));
      if (moved) {
        throw new SetupError(`Secure Home's engine is now at ${moved}, but it has to be at ${file}. Move it back, or give the drive its old letter in Windows' Disk Management, then try again. Nothing was changed.`);
      }
    }
    this.log("The engine's disk file is gone");
    return true;
  }

  #lostText() {
    return `The file ${path.win32.join(this.#engineFolder(), DISK)} was deleted or moved. Secure Home runs from it, so nothing is being recorded now.`;
  }

  /** Only called once the disk file is gone. This removes what Windows still remembers of it. */
  async #forgetEngine() {
    const { drives = [] } = await this.parts.look();
    const { code, output } = await this.parts.wsl.remove();
    this.log(`Removing the engine without a disk ended with ${code}: ${output}`);
    if (code !== 0) throw new SetupError(`Windows could not remove what is left of the old engine: ${output.slice(-300) || code}`);
    this.settings.save({ engineFolder: newEngineFolder(drives, this.local, [this.#engineFolder(), this.settings.values.storage]) });
  }

  /** People clean up their drives, and this folder looks like something left over. */
  #leaveNote() {
    const file = path.join(this.#engineFolder(), NOTE);
    if (fs.existsSync(file)) return;
    try {
      fs.writeFileSync(file, NOTE_TEXT);
    } catch (error) {
      this.log(`The note in the engine's folder: ${error.message}`);
    }
  }

  async #importEngine() {
    const folder = this.#engineFolder();
    fs.mkdirSync(folder, { recursive: true });
    this.settings.save({ importing: true });
    const { code, output } = await this.parts.wsl.importEngine(folder, path.join(this.resources, "engine.tar.gz"));
    this.log(`Import ended with ${code}: ${output}`);
    this.settings.save({ importing: false });
    if (code === 0) return;
    if (/0x80370102|0x80370114/i.test(output)) {
      throw new SetupError(NO_VIRTUALIZATION);
    }
    throw new SetupError(`The engine could not be installed. Windows said: ${output.slice(-300) || code}`);
  }

  async #updateProgram(known) {
    const { wsl } = this.parts;
    // Windows can add warnings of its own, for example about a proxy.
    if (known?.code === 0 && known.output.split(/\r?\n/).includes(this.version)) return;
    const input = fs.createReadStream(path.join(this.resources, "payload.tar.gz"));
    const { code, output } = await wsl.run(wsl.inside("/bin/sh", "-c", UNPACK, "unpack", this.version), { input, timeout: 600_000 });
    input.destroy();
    this.log(`Installing ${this.version} ended with ${code}: ${output}`);
    if (code !== 0) throw new SetupError(`Secure Home could not be installed in the engine: ${output.slice(-300) || code}`);
  }
}

module.exports = { EngineLost, RESTART, Setup, SetupError, UNPACK, WSL };
