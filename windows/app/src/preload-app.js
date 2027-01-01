"use strict";
// What the app's own pages may ask of it: setup, starting and settings.

const { contextBridge, ipcRenderer } = require("electron");

const ASK = ["inspect", "install", "restart-pc", "retry", "replace-engine", "settings", "save-settings", "sign-in", "report", "open-folder", "back"];

contextBridge.exposeInMainWorld("app", {
  ask: (what, ...details) => (ASK.includes(what) ? ipcRenderer.invoke(what, ...details) : Promise.reject(new Error("Unknown request"))),
  onProgress: (listener) => ipcRenderer.on("progress", (_event, step, percent) => listener(step, percent)),
  onButton: (listener) => ipcRenderer.on("button", (_event, name, id) => listener(name, id)),
  soundEnded: (id, problem) => ipcRenderer.send("sound-ended", id, problem),
  onSound: (listener) => ipcRenderer.on("sound", (_event, name) => listener(name)),
});
