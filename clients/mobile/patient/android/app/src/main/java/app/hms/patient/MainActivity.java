package app.hms.patient;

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
public class MainActivity extends BridgeActivity {

    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WebView webView = getBridge().getWebView();

        // window.print() does nothing in a web view: the site's app.js sends it here instead.
        webView.addJavascriptInterface(new Printing(), "HmsNative");

        // Export CSV, a PDF: into Downloads, signed in as the person who asked for it.
        webView.setDownloadListener((url, userAgent, disposition, mimeType, length) ->
            download(url, userAgent, disposition, mimeType));

        // Back goes back a page; on the first page it leaves the app as usual.
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (webView.canGoBack()) {
                    webView.goBack();
                } else {
                    setEnabled(false);
                    getOnBackPressedDispatcher().onBackPressed();
                    setEnabled(true);
                }
            }
        });
    }

    private void download(String url, String userAgent, String disposition, String mimeType) {
        if (url == null || !url.startsWith("http")) {
            Toast.makeText(this, R.string.hms_cannot_download, Toast.LENGTH_LONG).show();
            return;
        }
        String name = URLUtil.guessFileName(url, disposition, mimeType);
        DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
        String cookies = CookieManager.getInstance().getCookie(url);
        if (cookies != null) {
            request.addRequestHeader("Cookie", cookies);
        }
        request.addRequestHeader("User-Agent", userAgent);
        request.setTitle(name);
        request.setMimeType(mimeType);
        request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
        request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
        DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
        manager.enqueue(request);
        Toast.makeText(this, getString(R.string.hms_downloading, name), Toast.LENGTH_SHORT).show();
    }

    private class Printing {
        @JavascriptInterface
        public void print() {
            runOnUiThread(() -> {
                WebView webView = getBridge().getWebView();
                String title = webView.getTitle();
                String job = (title == null || title.isEmpty()) ? getString(R.string.app_name) : title;
                PrintManager printing = (PrintManager) getSystemService(PRINT_SERVICE);
                PrintDocumentAdapter adapter = webView.createPrintDocumentAdapter(job);
                printing.print(job, adapter, new PrintAttributes.Builder().build());
            });
        }
    }
}
