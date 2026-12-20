"""What the hospital's pages need from a phone, added to both apps' native projects.

    python clients/tools/native_setup.py

Safe to run again; run it after `npx cap add android` or `npx cap add ios` makes a project anew.

Android: files download (Export CSV, PDFs) into Downloads; Print opens the phone's printing;
the back button goes back a page before it leaves the app; the camera may be used for photos;
a hospital network's own http:// server may be reached.

iPhone: Print opens the phone's printing; the camera and photo library may be used, with the
reason shown when iOS asks; a hospital network's own http:// server may be reached.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "mobile"
APPS = {"staff": ("Hospital", "হাসপাতাল"), "patient": ("My Hospital", "আমার হাসপাতাল")}

MAIN_ACTIVITY = """package {package};

import android.app.DownloadManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.print.PrintAttributes;
import android.print.PrintDocumentAdapter;
import android.print.PrintManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.WebView;
import android.widget.Toast;
import androidx.activity.OnBackPressedCallback;
import com.getcapacitor.BridgeActivity;

/**
 * The hospital's pages in a web view, with what a phone's web view leaves out.
 * Written by clients/tools/native_setup.py.
 */
public class MainActivity extends BridgeActivity {{

    @Override
    public void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        WebView webView = getBridge().getWebView();

        // window.print() does nothing in a web view: the site's app.js sends it here instead.
        webView.addJavascriptInterface(new Printing(), "HmsNative");

        // Export CSV, a PDF: into Downloads, signed in as the person who asked for it.
        webView.setDownloadListener((url, userAgent, disposition, mimeType, length) ->
            download(url, userAgent, disposition, mimeType));

        // Back goes back a page; on the first page it leaves the app as usual.
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {{
            @Override
            public void handleOnBackPressed() {{
                if (webView.canGoBack()) {{
                    webView.goBack();
                }} else {{
                    setEnabled(false);
                    getOnBackPressedDispatcher().onBackPressed();
                    setEnabled(true);
                }}
            }}
        }});
    }}

    private void download(String url, String userAgent, String disposition, String mimeType) {{
        if (url == null || !url.startsWith("http")) {{
            Toast.makeText(this, R.string.hms_cannot_download, Toast.LENGTH_LONG).show();
            return;
        }}
        String name = URLUtil.guessFileName(url, disposition, mimeType);
        DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
        String cookies = CookieManager.getInstance().getCookie(url);
        if (cookies != null) {{
            request.addRequestHeader("Cookie", cookies);
        }}
        request.addRequestHeader("User-Agent", userAgent);
        request.setTitle(name);
        request.setMimeType(mimeType);
        request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
        request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
        DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
        manager.enqueue(request);
        Toast.makeText(this, getString(R.string.hms_downloading, name), Toast.LENGTH_SHORT).show();
    }}

    private class Printing {{
        @JavascriptInterface
        public void print() {{
            runOnUiThread(() -> {{
                WebView webView = getBridge().getWebView();
                String title = webView.getTitle();
                String job = (title == null || title.isEmpty()) ? getString(R.string.app_name) : title;
                PrintManager printing = (PrintManager) getSystemService(PRINT_SERVICE);
                PrintDocumentAdapter adapter = webView.createPrintDocumentAdapter(job);
                printing.print(job, adapter, new PrintAttributes.Builder().build());
            }});
        }}
    }}
}}
"""

STRINGS = {
    "values": {
        "hms_downloading": "Saving %1$s to Downloads",
        "hms_cannot_download": "This file cannot be saved from the app. Open the page on a computer.",
    },
    "values-bn": {
        "hms_downloading": "%1$s ডাউনলোড ফোল্ডারে রাখা হচ্ছে",
        "hms_cannot_download": "এই ফাইলটি অ্যাপ থেকে রাখা যায় না। কম্পিউটারে পাতাটি খুলুন।",
    },
}

IOS_CONTROLLER = """import Capacitor
import UIKit
import WebKit

/// The hospital's pages in a web view, with printing, which a phone's web view leaves out.
/// Written by clients/tools/native_setup.py.
class HmsViewController: CAPBridgeViewController, WKScriptMessageHandler {
    override open func capacitorDidLoad() {
        super.capacitorDidLoad()
        guard let content = webView?.configuration.userContentController else { return }
        content.add(self, name: "hmsPrint")
        let script = "window.print = function () { window.webkit.messageHandlers.hmsPrint.postMessage('print'); };"
        content.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "hmsPrint", let webView = webView else { return }
        let info = UIPrintInfo(dictionary: nil)
        info.outputType = .general
        info.jobName = webView.title ?? "Hospital"
        let printer = UIPrintInteractionController.shared
        printer.printInfo = info
        printer.printFormatter = webView.viewPrintFormatter()
        printer.present(animated: true, completionHandler: nil)
    }
}
"""

PLIST = {
    "NSCameraUsageDescription": "To take a patient's photo or a picture of a paper.",
    "NSPhotoLibraryUsageDescription": "To attach a photo or a scan you already have.",
}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def android(app):
    base = ROOT / app / "android" / "app" / "src" / "main"
    if not base.exists():
        return
    package = f"app.hms.{app}"
    write(
        base / "java" / Path(*package.split(".")) / "MainActivity.java",
        MAIN_ACTIVITY.format(package=package),
    )
    manifest = base / "AndroidManifest.xml"
    text = manifest.read_text(encoding="utf-8")
    wanted = [
        '<uses-permission android:name="android.permission.CAMERA" />',
        '<uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" android:maxSdkVersion="28" />',
        '<uses-feature android:name="android.hardware.camera" android:required="false" />',
    ]
    for line in wanted:
        if line not in text:
            text = text.replace("</manifest>", f"    {line}\n</manifest>")
    if "usesCleartextTraffic" not in text:
        text = text.replace(
            "<application\n", '<application\n        android:usesCleartextTraffic="true"\n', 1
        )
    write(manifest, text)
    english, bangla = APPS[app]
    for folder, words in STRINGS.items():
        path = base / "res" / folder / "strings.xml"
        text = (
            path.read_text(encoding="utf-8")
            if path.exists()
            else "<?xml version='1.0' encoding='utf-8'?>\n<resources>\n</resources>\n"
        )
        if folder == "values-bn":
            words = {"app_name": bangla, "title_activity_main": bangla, **words}
        for name, value in words.items():
            value = value.replace("'", "\\'")
            line = f'    <string name="{name}">{value}</string>'
            if f'name="{name}"' in text:
                text = re.sub(rf'    <string name="{name}">.*?</string>', line, text)
            else:
                text = text.replace("</resources>", f"{line}\n</resources>")
        write(path, text)


def ios(app):
    base = ROOT / app / "ios" / "App"
    if not base.exists():
        return
    write(base / "App" / "HmsViewController.swift", IOS_CONTROLLER)

    board = base / "App" / "Base.lproj" / "Main.storyboard"
    text = board.read_text(encoding="utf-8")
    text = text.replace(
        'customClass="CAPBridgeViewController" customModule="Capacitor"',
        'customClass="HmsViewController" customModule="App" customModuleProvider="target"',
    )
    write(board, text)

    project = base / "App.xcodeproj" / "project.pbxproj"
    text = project.read_text(encoding="utf-8")
    if "HmsViewController.swift" not in text:
        build_id, file_id = "A1B2C3D4E5F60718293A4B5C", "A1B2C3D4E5F60718293A4B5D"
        text = text.replace(
            "/* End PBXBuildFile section */",
            f"\t\t{build_id} /* HmsViewController.swift in Sources */ = {{isa = PBXBuildFile; "
            f"fileRef = {file_id} /* HmsViewController.swift */; }};\n/* End PBXBuildFile section */",
        )
        text = text.replace(
            "/* End PBXFileReference section */",
            f"\t\t{file_id} /* HmsViewController.swift */ = {{isa = PBXFileReference; "
            f"lastKnownFileType = sourcecode.swift; path = HmsViewController.swift; "
            f'sourceTree = "<group>"; }};\n/* End PBXFileReference section */',
        )
        text = text.replace(
            "\t\t\t\t504EC3071FED79650016851F /* AppDelegate.swift */,\n",
            "\t\t\t\t504EC3071FED79650016851F /* AppDelegate.swift */,\n"
            f"\t\t\t\t{file_id} /* HmsViewController.swift */,\n",
        )
        text = text.replace(
            "\t\t\t\t504EC3081FED79650016851F /* AppDelegate.swift in Sources */,\n",
            "\t\t\t\t504EC3081FED79650016851F /* AppDelegate.swift in Sources */,\n"
            f"\t\t\t\t{build_id} /* HmsViewController.swift in Sources */,\n",
        )
        assert text.count("HmsViewController.swift") == 6, "the Xcode project did not take the new file"
        write(project, text)

    plist = base / "App" / "Info.plist"
    text = plist.read_text(encoding="utf-8")
    additions = ""
    for key, reason in PLIST.items():
        if f"<key>{key}</key>" not in text:
            additions += f"\t<key>{key}</key>\n\t<string>{reason}</string>\n"
    if "<key>NSAppTransportSecurity</key>" not in text:
        additions += (
            "\t<key>NSAppTransportSecurity</key>\n\t<dict>\n"
            "\t\t<key>NSAllowsLocalNetworking</key>\n\t\t<true/>\n\t</dict>\n"
        )
    if additions:
        text = text.replace("</dict>\n</plist>", additions + "</dict>\n</plist>")
        write(plist, text)


if __name__ == "__main__":
    for name in APPS:
        android(name)
        ios(name)
    print("Native projects set up.")
