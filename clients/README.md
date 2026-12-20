# The hospital system's apps

Every screen lives on the hospital's server. The apps are that server in a window of their
own, with what a browser tab cannot do: an icon on the phone or the desktop, printing and
downloads from a phone, the camera for a patient's photo, and a first page that finds the
server.

| App | For | Opens at | Made with |
|---|---|---|---|
| **Hospital** (Android, iPhone) | staff | the sign-in, then the dashboard | Capacitor 7, `mobile/staff` |
| **My Hospital** (Android, iPhone) | patients | the patient portal | Capacitor 7, `mobile/patient` |
| **Hospital** (Windows, macOS, Linux) | staff | the sign-in, then the dashboard | Electron, `desktop` |
| Installed from the browser | both | as above | the site itself (`apps/core/webapp.py`) |

The last row needs no store: in Chrome or Edge, **Install** in the address bar; on an iPhone,
Safari's **Share → Add to Home Screen**. The portal installs as the patient app, everything
else as the staff app.

## How an app finds the server

The first page (`shared/start/`, the same in every app) asks for the server's address,
checks `https://<server>/.well-known/hms-app.json`, remembers it, and goes there. With
`server` set in `app.config.json` (or `HMS_SERVER_URL` when building) the app starts there
without asking; a build per deployment is then one setting. **Use another server** on the
sign-in page, or **File → Use another server** on the desktop, comes back to that first page.

`http://` is accepted only for a hospital's own network (10.x, 192.168.x, 172.16-31.x,
`.local`, `localhost`): a hospital running the system on a computer in the building.
Anything on the internet must be `https://`.

Nothing from the hospital's pages is kept on the phone or computer by the apps. The site's
service worker keeps the stylesheet, scripts, icons and a "no connection" page, never a page
of anybody's data.

## Building

What each build needs:

- **Android**: Node 20+, Java 21 (Temurin), the Android SDK with platform 35.
- **iPhone**: a Mac with Xcode and CocoaPods.
- **Desktop**: Node 22+ (Electron 45 needs it). A Windows installer builds on Windows, a `.dmg` on a Mac, an
  AppImage on Linux.

### On GitHub (every platform, no tools needed here)

`.github/workflows/apps.yml` builds all of them when `clients/` changes, or by hand from
**Actions → apps → Run workflow**, where the server the apps start with can be given. The
files are under the run's **Artifacts**: Android `.apk` files to install on a phone, iPhone
builds for the Simulator, and the desktop installers.

### On this computer

```powershell
cd clients/mobile
npm ci
node ../tools/prepare.mjs staff staff/www
cd staff
npx cap sync android
cd android
./gradlew assembleDebug        # app/build/outputs/apk/debug/app-debug.apk
```

The same with `patient` for the patient app. `npx cap open android` opens it in Android
Studio; on a Mac, `npx cap sync ios` and `npx cap open ios` open it in Xcode.

```powershell
cd clients/desktop
npm ci
npm start          # run it
npm run dist       # the installer for this computer, in dist/
```

### Starting a native project again

`npx cap add android` or `npx cap add ios` makes a fresh project; then run both of these from
the repository's root to put back what the hospital's pages need (printing, downloads, the
back button, the camera, a hospital network's own server, the icons):

```powershell
python clients/tools/native_setup.py
python clients/tools/make_icons.py
```

## Before a store

- **App ids.** `app.hms.staff`, `app.hms.patient` and `app.hms.desktop` are placeholders. Set
  your own (`com.yourcompany.hospital`) in `mobile/*/capacitor.config.json` and
  `desktop/package.json` *before* the first upload: a store never lets an app change it.
  For the phone apps, change it before `npx cap add`, or follow Capacitor's guide to rename
  a native project.
- **Which servers.** `allowNavigation: ["*"]` lets the phone apps open any server the person
  types. For a single deployment, narrow it in both `capacitor.config.json` files (for
  example `["hms.example.com", "*.hms.example.com"]`).
- **Signing.** Google Play: a release keystore and `./gradlew bundleRelease`. App Store: an
  Apple Developer account, then Product → Archive in Xcode. Windows: a code-signing
  certificate (`CSC_LINK`, `CSC_KEY_PASSWORD`), or SmartScreen warns. macOS: a Developer ID
  and notarisation.
- **Store rules.** Apple asks that an app do more than show a website. The staff app is for
  a hospital's own staff: Apple's *Custom Apps* (Apple Business Manager) or an internal
  distribution is the usual route. Google Play takes it as it is.

## What the apps do not do yet

- No push notifications: they need a Firebase project and an Apple push certificate.
- On an iPhone, Export CSV opens the file instead of saving it.
- Capacitor 7, not 9: Capacitor 9 needs Node 24 and this computer has Node 20. Moving up is
  `npm i @capacitor/{core,cli,android,ios}@latest` in each app after installing Node 24,
  then `npx cap sync`; check its notes for the Android and Java versions it asks for.
