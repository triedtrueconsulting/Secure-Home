"use strict";
// The Secure Home window, its tray icon, and everything that ties the parts together.

const { execFile } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { app, BrowserWindow, dialog, ipcMain, Menu, Notification, powerMonitor, powerSaveBlocker, session, shell, Tray } = require("electron");

const { Alerts } = require("./alerts");
const { Door, PhoneEntrance, WindowProxy } = require("./door");
const host = require("./host");
const { Link } = require("./link");
const { KEEP_FREE_GB, Settings, engineFolder, largestSize, newEngineFolder, storageProblem, suggestSize, suggestStorage } = require("./settings");
const { EngineLost, Setup, SetupError } = require("./setup");
const { Sounds } = require("./sounds");
const { Wifi } = require("./wifi");
const wsl = require("./wsl");

const HOME = "http://127.0.0.1:8080/";
const FRIGATE = "http://127.0.0.1:5000/";
const FOLDER = "Secure-Home";
const LOCAL = () => path.join(process.env.LOCALAPPDATA ?? app.getPath("userData"), "Secure Home");
const NETWORK_MS = 10_000;
const LOG_BYTES = 2_000_000;
const RETRY_PAGE_MS = 2000;
const SIGN_IN_MS = 10 * 60_000;
// Installed next to the program, or collected by prepare.sh in the repository
const RESOURCES = app.isPackaged ? process.resourcesPath : path.join(__dirname, "..", "engine");
const SCRIPTS = app.isPackaged ? path.join(process.resourcesPath, "setup") : path.join(__dirname, "..", "setup");
const PAGES = path.join(__dirname, "..", "pages");
const ASSETS = path.join(__dirname, "..", "assets", "generated");

app.setAppUserModelId("com.triedtrueconsulting.securehome");
app.commandLine.appendSwitch("disable-component-update"); // nothing here needs downloads from Google
app.commandLine.appendSwitch("autoplay-policy", "no-user-gesture-required");
if (!app.requestSingleInstanceLock()) app.exit();

let window = null;
let speaker = null;
let tray = null;
let settings = null;
let setup = null;
let link = null;
let wifi = null;
let quitting = false;
let shown = null; // which page the window shows: "setup", "starting", "settings" or "home"
let ready = false;
let installing = false;
let silent = false;
let lastProblem = null;
let engineSaid = null;
// Windows starts the app with this every 5 minutes, in case it stopped by itself.
const watched = process.argv.includes("--watch");
const door = new Door();
const proxy = new WindowProxy(door);
const phones = new PhoneEntrance(door);

function log(text) {
  try {
    const file = path.join(app.getPath("logs"), "secure-home.log");
    fs.mkdirSync(path.dirname(file), { recursive: true });
    if (fs.existsSync(file) && fs.statSync(file).size > LOG_BYTES) fs.renameSync(file, `${file}.old`);
    fs.appendFileSync(file, `${new Date().toISOString()} ${text}\n`);
  } catch {
    // A full disk must not stop the app.
  }
}
process.on("uncaughtException", (error) => log(`Unexpected: ${error.stack}`));
process.on("unhandledRejection", (error) => log(`Unexpected: ${error?.stack ?? error}`));

// The window

/** The engine's page and the app's own pages may ask for different things, which is fixed here. */
function createWindow(home) {
  window = new BrowserWindow({
    title: "Secure Home",
    icon: path.join(ASSETS, "icon.png"),
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 600,
    show: false,
    backgroundColor: "#141415",
    autoHideMenuBar: true,
    webPreferences: {
      session: home ? session.fromPartition("persist:home") : session.defaultSession,
      preload: path.join(__dirname, home ? "preload.js" : "preload-app.js"),
      sandbox: true,
      contextIsolation: true,
      spellcheck: false,
    },
  });
  // Windows is shutting down or signing out, and may not wait for anything else.
  window.on("session-end", () => link?.leave());
  window.on("close", (event) => {
    if (quitting) return;
    event.preventDefault(); // it keeps watching from the tray
    window.hide();
    if (!settings.values.toldAboutTray) {
      settings.save({ toldAboutTray: true });
      new Notification({ title: "Secure Home keeps recording", body: "Open it again from its icon next to the clock. To stop recording, right-click the icon and choose Quit." }).show();
    }
  });
  window.webContents.on("before-input-event", (event, input) => {
    if (input.type !== "keyDown" || input.key !== "F11") return;
    event.preventDefault();
    window.setFullScreen(!window.isFullScreen());
  });
  if (settings.values.fullScreen) window.setFullScreen(true);
}

/** Only our own pages, and Frigate inside them. */
function guard(contents) {
  const allowed = (address) => address.startsWith(HOME) || address.startsWith(FRIGATE) || address === "about:blank" || address === "about:srcdoc";
  contents.on("will-frame-navigate", (event) => { if (!allowed(event.url)) event.preventDefault(); });
  contents.on("will-attach-webview", (event) => event.preventDefault());
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
}

async function show(page) {
  if (shown === page) return;
  const before = shown;
  shown = page;
  if ((page === "home") !== (before === "home") && before !== null) rebuildWindow(page === "home");
  if (page !== "home") {
    await window.loadFile(path.join(PAGES, `${page}.html`)).catch((error) => log(`Page ${page}: ${error.message}`));
    return;
  }
  await loadHome();
}

function rebuildWindow(home) {
  const old = window;
  const visible = old.isVisible();
  const bounds = old.getNormalBounds();
  const state = { maximized: old.isMaximized(), full: old.isFullScreen(), minimized: old.isMinimized() };
  createWindow(home);
  window.setBounds(bounds);
  if (state.full) window.setFullScreen(true);
  else if (state.maximized && visible) window.maximize();
  if (state.minimized) window.minimize();
  else if (visible) window.show();
  old.destroy();
}

async function loadHome() {
  const contents = window.webContents;
  try {
    await contents.loadURL(HOME);
  } catch (error) {
    if (contents.isDestroyed() || shown !== "home") return;
    log(`The dashboard did not open yet: ${error.message}`);
    setTimeout(() => { if (shown === "home" && !contents.isDestroyed()) loadHome(); }, RETRY_PAGE_MS);
  }
}

function bringUp() {
  if (!window) return;
  if (window.isMinimized()) window.restore();
  window.show();
  window.moveTop();
  window.focus();
}

// Alerts

function raise({ title, text, urgent, repeated }) {
  const { sound, openOnAlert } = settings.values;
  if (sound && !repeated) speaker?.webContents.send("sound", urgent ? "urgent" : "notice");
  const note = new Notification({ title, body: text.replace(/\n/g, " "), silent: true, urgency: urgent ? "critical" : "normal", timeoutType: urgent ? "never" : "default" });
  note.on("click", () => openPage("watch"));
  note.show();
  if (openOnAlert) {
    openPage("watch");
    window.flashFrame(true);
    window.once("focus", () => window.flashFrame(false));
  }
}

function openPage(page) {
  bringUp();
  if (shown === "home") window.webContents.send("open-page", page);
}

function seen(status) {
  if (status.silent === silent) return;
  silent = status.silent;
  updateTray();
}

const alerts = new Alerts(door, raise, seen);

const sounds = new Sounds(door, (name, id) => speaker?.webContents.send("button", name, id));
ipcMain.on("sound-ended", (event, id, problem) => {
  if (event.sender === speaker?.webContents) sounds.ended(id, problem);
});

// The tray

function updateTray() {
  if (!tray) return;
  const state = lastProblem ? "Not recording: needs attention" : !ready ? "Starting" : silent ? "Silent mode is on" : "Watching";
  tray.setToolTip(`Secure Home. ${state}`);
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: state, enabled: false },
    { type: "separator" },
    { label: "Open Secure Home", click: bringUp },
    { label: "Storage and app settings", click: openSettings, enabled: settings.values.setUp },
    { type: "separator" },
    { label: "Quit and stop recording", click: () => quit(true) },
  ]));
}

function openSettings() {
  bringUp();
  show("settings");
}

async function quit(ask) {
  if (ask && settings.values.setUp) {
    const { response } = await dialog.showMessageBox({ type: "warning", title: "Secure Home", message: "Stop recording?", detail: "This PC stops watching the cameras until you open Secure Home again. Unless a connected TrueNAS takes over, nothing is recorded until then.", buttons: ["Keep recording", "Quit and stop recording"], defaultId: 0, cancelId: 0 });
    if (response !== 1) return;
    settings.save({ stopped: true });
  }
  quitting = true;
  alerts.stop();
  sounds.stop();
  await wifi?.stop().catch((error) => log(`Wi-Fi: ${error.message}`));
  phones.close();
  tray?.destroy();
  if (link) await link.stop().catch((error) => log(`Stopping the engine: ${error.message}`));
  app.quit();
}

// The engine

function describe() {
  const { storage, maxGb } = settings.values;
  const addresses = host.lanAddresses();
  return {
    address: addresses[0] ?? null,
    away: host.awayAddress(),
    networks: host.networks(addresses),
    storage: engineFolder(path.win32.join(storage, "Recordings")),
    max_gb: maxGb,
    keep_free_gb: KEEP_FREE_GB,
    zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  };
}

function makeStorage() {
  try {
    fs.mkdirSync(path.join(settings.values.storage, "Recordings"), { recursive: true });
  } catch (error) {
    log(`The folder for recordings: ${error.message}`); // the dashboard shows it is missing
  }
}

function startEngine() {
  if (link) return;
  makeStorage();
  link = new Link(wsl, door, describe, log);
  link.on("ready", async () => {
    // Opened too early, the window would show an empty error page and stay on it.
    if (!(await door.answers())) return;
    ready = true;
    updateTray();
    if (shown === "starting") show("home");
  });
  link.on("lost", () => {
    ready = false;
    updateTray();
    if (shown === "home") show("starting");
  });
  link.on("problem", (text) => { engineSaid = text; });
  link.start();
  alerts.start();
  sounds.start();
  wifi = new Wifi({
    door,
    run: (words, timeout) => host.runScript(path.join(SCRIPTS, "wifi.ps1"), words, timeout),
    settings,
    log,
  });
  wifi.start();
  const network = () => {
    // On a camera's Wi-Fi for a moment. That is not a network to serve or to search.
    if (wifi.busy) return;
    phones.listenOn([...host.lanAddresses(), host.awayAddress()].filter(Boolean));
    link.update();
  };
  const lan = async () => { if (!wifi.busy) link.tellLan(await host.routerAnswers(host.lanAddresses())); };
  network();
  setInterval(() => lan().catch((error) => log(`Looking for the router: ${error.message}`)), NETWORK_MS);
  setInterval(network, NETWORK_MS);
}

/** Open the app when the owner signs in, and again if it stops by itself. */
function startWithWindows(wanted) {
  app.setLoginItemSettings({ openAtLogin: wanted, args: ["--hidden"] });
  host.runScript(path.join(SCRIPTS, "watch.ps1"), ["-Program", process.execPath, "-Turn", wanted ? "on" : "off"])
    .then(({ code }) => { if (code) log(`Windows does not watch the app: ${code}`); })
    .catch((error) => log(`Windows does not watch the app: ${error.message}`));
}

/** When Windows signed in by itself, whoever stands at the PC must still need the password. */
async function lockAfterStart() {
  if (process.argv.includes("--hidden") && await host.signsInForUs()) execFile("rundll32.exe", ["user32.dll,LockWorkStation"]);
}

/** Make this PC ready, or find out that it is. Runs at every start, which also installs a new version. */
async function prepare(how = {}) {
  if (installing) return { result: "busy" };
  installing = true;
  lastProblem = null;
  updateTray();
  try {
    const result = await setup.run((step, percent) => window.webContents.send("progress", step, percent), how);
    if (result === "ready") {
      startWithWindows(settings.values.startWithWindows);
      startEngine();
    } else {
      // Setup goes on by itself after the restart.
      app.setLoginItemSettings({ openAtLogin: true });
    }
    return { result };
  } catch (error) {
    log(`Setup stopped: ${error.stack}`);
    lastProblem = error instanceof SetupError ? error.message : "Something unexpected went wrong. Restart the PC and open Secure Home again. If that does not help, save a report on this page.";
    return { result: error instanceof EngineLost ? "lost" : "problem", text: lastProblem, storage: settings.values.storage };
  } finally {
    installing = false;
    updateTray();
  }
}

// What the app's own pages may ask

function answer(name, action) {
  ipcMain.handle(name, (event, ...details) => {
    if (!event.senderFrame?.url.startsWith("file:") || shown === "home") throw new Error("Not allowed");
    return action(...details);
  });
}

answer("inspect", async () => {
  const seenHere = await setup.inspect();
  const { drives } = seenHere.pc;
  return {
    ...seenHere,
    drives: drives.map((drive) => ({ ...drive, most: largestSize(drive), suggested: suggestSize(drive) })),
    suggestion: suggestStorage(drives),
    chosen: settings.values.storage ? { drive: settings.values.storage.slice(0, 2), maxGb: settings.values.maxGb } : null,
  };
});

answer("install", async ({ drive, maxGb }) => {
  const { pc } = await setup.inspect();
  const text = storageProblem(pc.drives, drive, maxGb);
  if (text) return { result: "choice", text };
  settings.save({ storage: `${drive}\\${FOLDER}`, maxGb, engineFolder: settings.values.engineFolder ?? newEngineFolder(pc.drives, LOCAL(), [drive]) });
  makeStorage();
  const answered = await prepare();
  if (answered.result === "ready") show(ready ? "home" : "starting");
  return answered;
});

async function goOn(how) {
  const answered = await prepare(how);
  if (answered.result === "ready") show(ready ? "home" : "starting");
  return answered;
}
answer("retry", () => goOn());
answer("replace-engine", () => goOn({ replace: true }));
answer("restart-pc", () => execFile("shutdown.exe", ["/r", "/t", "0"]));
answer("back", () => show(ready ? "home" : "starting"));
answer("open-folder", () => shell.openPath(settings.values.storage));

async function currentState() {
  const { storage, maxGb, startWithWindows, openOnAlert, sound, fullScreen } = settings.values;
  const { drives, signsIn } = await host.look(SCRIPTS);
  const drive = drives.find(({ name }) => name === storage.slice(0, 2));
  const status = await door.getJson("/api/status").catch(() => null);
  return {
    storage, maxGb, startWithWindows, openOnAlert, sound, fullScreen, signsIn,
    engineFolder: settings.values.engineFolder,
    drives: drives.map((one) => ({ ...one, most: largestSize(one), suggested: suggestSize(one) })),
    drive: drive ?? null,
    used: status ? Math.max(maxGb * status.disk_used_percent / 100, 0) : 0,
    version: app.getVersion(),
    engine: setup.version,
    phones: phones.problem,
    problem: engineSaid,
  };
}
answer("settings", currentState);

answer("save-settings", async (wanted) => {
  const state = await currentState();
  const drive = String(wanted.drive);
  const same = state.storage.startsWith(drive);
  // Making the limit smaller is always possible: the oldest recordings go.
  if (!wanted.startWithWindows && await host.signsInForUs()) return { text: "Click Stop signing in by itself first. Otherwise the PC would stay open to anybody after a restart." };
  const smaller = same && Number.isInteger(wanted.maxGb) && wanted.maxGb >= 20 && wanted.maxGb <= state.maxGb;
  const text = smaller ? null : storageProblem(state.drives, drive, wanted.maxGb, same ? state.used : 0);
  if (text) return { text };
  const flags = Object.fromEntries(["startWithWindows", "openOnAlert", "sound", "fullScreen"].map((key) => [key, wanted[key] === true]));
  settings.save({ ...flags, maxGb: wanted.maxGb, storage: same ? state.storage : `${drive}\\${FOLDER}` });
  startWithWindows(flags.startWithWindows);
  makeStorage();
  engineSaid = null;
  link?.update();
  return { saved: true };
});

/** Ask Windows to sign in by itself after a power cut. Windows asks for the password, not this app. */
answer("sign-in", async (wanted) => {
  // The app is what locks the screen afterwards.
  if (wanted && !settings.values.startWithWindows) return { text: "First tick Start when I sign in to Windows, and save." };
  const { code } = await host.runScript(path.join(SCRIPTS, "signin.ps1"), ["-Turn", wanted ? "on" : "off"], SIGN_IN_MS);
  if (code) log(`Changing the sign-in ended with ${code}`);
  return { text: host.signInProblem(code) };
});

// Encoded, because quotes inside quotes don't get through wsl.exe unharmed
const CAMERA_STATUS = Buffer.from("import urllib.request as u\nprint(u.urlopen('http://127.0.0.1:8710/status', timeout=10).read().decode())\n").toString("base64");

/** A file with the logs, for finding out what went wrong. It has no passwords or pictures. */
answer("report", async () => {
  const { filePath } = await dialog.showSaveDialog(window, { defaultPath: path.join(app.getPath("desktop"), "secure-home-report.txt") });
  if (!filePath) return { text: "" };
  const parts = [`Secure Home ${app.getVersion()}, engine ${setup.version}, Windows ${os.release()}`];
  const add = async (title, work) => {
    parts.push(`\n== ${title}`);
    parts.push(String(await work().catch((error) => error.message)));
  };
  await add("This PC", async () => JSON.stringify(await host.look(SCRIPTS), null, 2));
  await add("The app", async () => fs.readFileSync(path.join(app.getPath("logs"), "secure-home.log"), "utf8").slice(-100_000));
  await add("The network of this PC", async () => (await host.runScript(path.join(SCRIPTS, "network.ps1"))).stdout);
  await add("Settings", async () => JSON.stringify(settings.values, null, 2));
  await add("Folders", async () => {
    const { engineFolder: engine, storage } = settings.values;
    const size = (file) => { try { return `${(fs.statSync(file).size / 1e9).toFixed(1)} GB`; } catch (error) { return error.code; } };
    const disk = path.join(engine ?? path.join(LOCAL(), "engine"), "ext4.vhdx");
    return `${disk}: ${size(disk)}\r\n${storage}: ${storage && fs.existsSync(storage) ? "there" : "missing"}`;
  });
  await add("WSL", async () => (await wsl.run(["--version"], { timeout: 20_000 })).output);
  await add("WSL systems", async () => (await wsl.run(["--list", "--verbose"], { timeout: 20_000 })).output);
  if (settings.values.setUp) {
    await add("The engine", async () => (await wsl.run(wsl.inside("/bin/sh", "-c", `echo ${CAMERA_STATUS} | base64 -d | python3 2>&1 | tail -n 1; systemctl --no-pager list-units 'secure-home*' docker.service; docker ps -a; df -h / /srv; ip -4 addr; ip route; ip rule; cat /etc/resolv.conf; journalctl --no-pager -n 400 -u 'secure-home*'`), { timeout: 60_000 })).output);
  }
  fs.writeFileSync(filePath, parts.join("\r\n"));
  return { text: `Saved to ${filePath}` };
});

ipcMain.on("open-settings", (event) => {
  if (event.senderFrame?.url.startsWith(HOME)) openSettings();
});

// Start

app.on("login", (event, _contents, _details, about, answered) => {
  if (!about.isProxy) return;
  event.preventDefault();
  answered(proxy.user, proxy.password);
});
app.on("web-contents-created", (_event, contents) => {
  guard(contents);
  contents.on("render-process-gone", (_gone, { reason }) => {
    if (quitting || contents !== window?.webContents || reason === "clean-exit") return;
    log(`The page stopped: ${reason}`);
    setTimeout(() => { if (!contents.isDestroyed()) contents.reload(); }, RETRY_PAGE_MS);
  });
});
app.on("second-instance", (_event, words) => {
  // Windows only looked whether the app is still there.
  if (!words.includes("--watch") && !words.includes("--hidden")) bringUp();
});
app.on("window-all-closed", () => {});
app.on("before-quit", () => { quitting = true; });

app.whenReady().then(async () => {
  settings = new Settings(app.getPath("userData"));
  if (watched && (settings.values.stopped || !settings.values.setUp)) return app.exit();
  if (settings.values.stopped) settings.save({ stopped: false });
  if (watched) log("The app had stopped by itself, so Windows opened it again");
  lockAfterStart().catch((error) => log(`Locking the screen: ${error.message}`));
  await proxy.start();
  const home = session.fromPartition("persist:home");
  await home.setProxy({ proxyRules: `http://127.0.0.1:${proxy.port}`, proxyBypassRules: "<-loopback>" });
  home.setPermissionRequestHandler((_contents, permission, answered) => answered(["fullscreen", "clipboard-sanitized-write"].includes(permission)));

  setup = new Setup({
    parts: {
      wsl,
      look: () => host.look(SCRIPTS),
      elevate: async (file, sha256) => (await host.runScript(path.join(SCRIPTS, "elevate.ps1"), ["-Package", file, "-Sha256", sha256], 45 * 60_000)).code,
      fetch: (url) => fetch(url),
      uptime: os.uptime,
    },
    settings,
    resources: RESOURCES,
    temporary: app.getPath("temp"),
    local: LOCAL(),
    log,
  });

  tray = new Tray(path.join(ASSETS, process.platform === "win32" ? "icon.ico" : "icon.png"));
  tray.on("click", bringUp);
  updateTray();
  speaker = new BrowserWindow({ show: false, webPreferences: { preload: path.join(__dirname, "preload-app.js"), sandbox: true, backgroundThrottling: false } });
  speaker.loadFile(path.join(PAGES, "speaker.html"));
  createWindow(false);
  powerSaveBlocker.start("prevent-app-suspension"); // the PC must not go to sleep
  powerMonitor.on("suspend", () => link?.leave());
  powerMonitor.on("resume", () => link?.woke());

  const hidden = process.argv.includes("--hidden") && settings.values.setUp;
  await show(settings.values.setUp ? "starting" : "setup");
  if (!hidden) window.show();
  if (settings.values.setUp) {
    // Also installs what a new version of the app brought along.
    const { result } = await prepare();
    if (result !== "ready") {
      await show("setup");
      bringUp();
    }
  }
});
