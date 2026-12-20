// The hospital system as a desktop app: one window on the hospital's server.
//
// The first page (start/, the same one the phone apps open on) asks for the server's
// address, checks it and remembers it. After that the window is the hospital's own pages,
// with the computer's printing, downloads and camera, and nothing else of the computer's.
const { app, BrowserWindow, Menu, dialog, session, shell } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const START = path.join(__dirname, "start", "index.html");
const AGENT = `HMSApp/1 (staff; desktop)`;
const STATE = () => path.join(app.getPath("userData"), "window.json");
const CHANGE = "/app/change-server/";

let win = null;

function readState() {
  try {
    return JSON.parse(fs.readFileSync(STATE(), "utf8"));
  } catch {
    return { width: 1360, height: 860 };
  }
}

function saveState() {
  if (!win || win.isDestroyed()) return;
  const bounds = win.getNormalBounds();
  fs.writeFileSync(STATE(), JSON.stringify({ ...bounds, maximized: win.isMaximized() }));
}

function showStart(change) {
  win.loadFile(START, change ? { query: { change: "1" } } : undefined);
}

/** The server this window is on, or null on the app's own start page. */
function serverOrigin() {
  const url = win && win.webContents.getURL();
  if (!url || !/^https?:/.test(url)) return null;
  return new URL(url).origin;
}

function isOurs(url) {
  if (url.startsWith("file:")) return url.startsWith(pathToFileURL(path.dirname(START)).href);
  const origin = serverOrigin();
  try {
    return origin !== null && new URL(url).origin === origin;
  } catch {
    return false;
  }
}

function createWindow() {
  const state = readState();
  win = new BrowserWindow({
    width: state.width,
    height: state.height,
    x: state.x,
    y: state.y,
    minWidth: 960,
    minHeight: 640,
    show: false,
    title: "Hospital",
    icon: path.join(__dirname, "build", "icon.png"),
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      spellcheck: true,
    },
  });
  if (state.maximized) win.maximize();
  win.webContents.setUserAgent(`${win.webContents.getUserAgent()} ${AGENT}`);
  win.once("ready-to-show", () => win.show());
  win.on("close", saveState);

  // The start page goes to the server; the server's pages stay on it. "Use another server"
  // on the sign-in page comes back here; anything else opens in the computer's browser.
  win.webContents.on("will-navigate", (event, url) => {
    let target;
    try {
      target = new URL(url);
    } catch {
      event.preventDefault();
      return;
    }
    if (target.pathname === CHANGE) {
      event.preventDefault();
      showStart(true);
      return;
    }
    const fromStart = win.webContents.getURL().startsWith("file:");
    if (fromStart && /^https?:$/.test(target.protocol)) return;
    if (!isOurs(url)) {
      event.preventDefault();
      if (/^https?:$/.test(target.protocol)) shell.openExternal(url);
    }
  });

  // A page opened in a new tab (a receipt to print, a report): a window of its own when it is
  // the hospital's; the computer's browser for anything else.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isOurs(url)) {
      return {
        action: "allow",
        overrideBrowserWindowOptions: {
          autoHideMenuBar: true,
          webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
        },
      };
    }
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });

  // The server is unreachable: back to the start page, which says so and offers to retry.
  win.webContents.on("did-fail-load", (event, code, description, url, isMainFrame) => {
    if (isMainFrame && code !== -3 && /^https?:/.test(url)) showStart(false);
  });

  win.webContents.on("page-title-updated", (event, title) => {
    event.preventDefault();
    win.setTitle(title || "Hospital");
  });

  showStart(false);
  snapshotForTests();
}

// The camera (a patient's photo), the clipboard and notifications, for the hospital's own pages.
function permissions() {
  const allowed = new Set(["media", "clipboard-sanitized-write", "notifications", "fullscreen"]);
  session.defaultSession.setPermissionRequestHandler((contents, permission, callback, details) => {
    callback(allowed.has(permission) && isOurs(details.requestingUrl || contents.getURL()));
  });
  session.defaultSession.setPermissionCheckHandler((contents, permission, origin) => {
    return allowed.has(permission) && contents !== null && isOurs(origin);
  });
}

function menu() {
  const template = [
    ...(process.platform === "darwin" ? [{ role: "appMenu" }] : []),
    {
      label: "&File",
      submenu: [
        { label: "Use another server...", click: () => showStart(true) },
        { type: "separator" },
        { label: "Print...", accelerator: "CmdOrCtrl+P", click: () => win.webContents.print() },
        { type: "separator" },
        process.platform === "darwin" ? { role: "close" } : { role: "quit" },
      ],
    },
    { role: "editMenu" },
    {
      label: "&View",
      submenu: [
        { label: "Back", accelerator: "Alt+Left", click: () => win.webContents.navigationHistory.goBack() },
        { label: "Forward", accelerator: "Alt+Right", click: () => win.webContents.navigationHistory.goForward() },
        { role: "reload" },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
        ...(app.isPackaged ? [] : [{ role: "toggleDevTools" }]),
      ],
    },
    {
      label: "&Help",
      submenu: [
        {
          label: "About",
          click: () =>
            dialog.showMessageBox(win, {
              type: "info",
              title: "Hospital",
              message: `Hospital ${app.getVersion()}`,
              detail: `Server: ${serverOrigin() || "not chosen yet"}`,
            }),
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

// For checking a build: HMS_SNAPSHOT=<file.png> saves what the window shows, then quits.
function snapshotForTests() {
  const target = process.env.HMS_SNAPSHOT;
  if (!target) return;
  const wait = Number(process.env.HMS_SNAPSHOT_WAIT || 4000);
  win.webContents.on("did-finish-load", () => {
    setTimeout(async () => {
      const image = await win.webContents.capturePage();
      fs.writeFileSync(target, image.toPNG());
      fs.writeFileSync(`${target}.txt`, win.webContents.getURL());
      app.quit();
    }, wait);
  });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  app.whenReady().then(() => {
    permissions();
    menu();
    createWindow();
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  });
  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });
}
