import Capacitor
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
