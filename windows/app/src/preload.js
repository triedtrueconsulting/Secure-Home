"use strict";
// The few things the engine's page may ask of the app.

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("secureHome", {
  openSettings: () => ipcRenderer.send("open-settings"),
  onOpen: (listener) => ipcRenderer.on("open-page", (_event, page) => listener(String(page))),
});
