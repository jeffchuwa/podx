// Podx.app: a native window around podx's local web interface.
//
// The app bundles its own Python (Contents/Resources/python) with podx installed in its
// site-packages, starts `python -m podx serve --app --port 0`, reads the URL from the JSON
// line the server prints, and shows that page in a WKWebView. The server exits when the
// app closes its stdin, so it never outlives the app. Updates come through Sparkle.
import Cocoa
import Sparkle
import WebKit

let repoURL = URL(string: "https://github.com/jeffchuwa/podx")!
let fullDiskAccessURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")!
let logURL = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Logs/Podx/podx.log")

// MARK: - The bundled podx server

final class ServerProcess {
    private var process: Process?
    private var stdinPipe: Pipe?
    private var stdoutBuffer = Data()
    private var readyHandler: ((Result<URL, String>) -> Void)?
    private(set) var recentLog = ""
    /// Called on the main queue when the server exits by itself (not through stop()).
    var onExit: ((Int32) -> Void)?
    private var stopping = false

    var isRunning: Bool { process?.isRunning ?? false }

    static var python: URL {
        Bundle.main.resourceURL!.appendingPathComponent("python/bin/python3")
    }

    func start(ready: @escaping (Result<URL, String>) -> Void) {
        stopping = false
        stdoutBuffer = Data()
        recentLog = ""
        readyHandler = ready

        let proc = Process()
        proc.executableURL = Self.python
        // -I: ignore PYTHON* variables and the user's site-packages; -B: never write .pyc
        // files, which would change the signed bundle.
        proc.arguments = ["-I", "-B", "-m", "podx", "serve", "--app", "--port", "0"]
        proc.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        proc.environment = Self.environment()

        let input = Pipe(), output = Pipe(), errors = Pipe()
        proc.standardInput = input
        proc.standardOutput = output
        proc.standardError = errors
        stdinPipe = input

        try? FileManager.default.createDirectory(
            at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        let banner = "\n=== Podx \(Bundle.main.version) started \(Date()) ===\n"
        appendToLog(Data(banner.utf8))

        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            DispatchQueue.main.async { self?.consumeStdout(data) }
        }
        errors.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            appendToLog(data)
            DispatchQueue.main.async {
                guard let self else { return }
                self.recentLog += String(decoding: data, as: UTF8.self)
                if self.recentLog.count > 6000 { self.recentLog = String(self.recentLog.suffix(4000)) }
            }
        }
        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self else { return }
                output.fileHandleForReading.readabilityHandler = nil
                errors.fileHandleForReading.readabilityHandler = nil
                if let handler = self.readyHandler {
                    self.readyHandler = nil
                    handler(.failure("The podx service stopped while starting (exit \(p.terminationStatus))."))
                }
                if !self.stopping { self.onExit?(p.terminationStatus) }
            }
        }
        do {
            try proc.run()
            process = proc
        } catch {
            readyHandler = nil
            ready(.failure("Could not start the bundled Python: \(error.localizedDescription)"))
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in
            guard let self, let handler = self.readyHandler else { return }
            self.readyHandler = nil
            handler(.failure("The podx service did not start within 30 seconds."))
            self.stop()
        }
    }

    private static func environment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        for key in env.keys where key.hasPrefix("PYTHON") { env.removeValue(forKey: key) }
        env["PYTHONDONTWRITEBYTECODE"] = "1"   // also for the helper processes podx starts
        env["PYTHONUTF8"] = "1"
        // The bundled OpenSSL has no certificate store of its own; macOS keeps one here.
        if env["SSL_CERT_FILE"] == nil, FileManager.default.fileExists(atPath: "/etc/ssl/cert.pem") {
            env["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"
        }
        return env
    }

    private func consumeStdout(_ data: Data) {
        guard !data.isEmpty, readyHandler != nil else { return }
        stdoutBuffer.append(data)
        while let newline = stdoutBuffer.firstIndex(of: 0x0A) {
            let line = stdoutBuffer[stdoutBuffer.startIndex..<newline]
            stdoutBuffer.removeSubrange(stdoutBuffer.startIndex...newline)
            guard let object = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any],
                  let raw = object["url"] as? String, let url = URL(string: raw) else { continue }
            let handler = readyHandler
            readyHandler = nil
            handler?(.success(url))
            return
        }
    }

    /// Closes the server's stdin, which makes it shut down; kills it if it lingers.
    func stop(then done: (() -> Void)? = nil) {
        stopping = true
        guard let proc = process, proc.isRunning else { done?(); return }
        try? stdinPipe?.fileHandleForWriting.close()
        DispatchQueue.global().async {
            let deadline = Date().addingTimeInterval(3)
            while proc.isRunning && Date() < deadline { usleep(50_000) }
            if proc.isRunning { proc.terminate() }
            DispatchQueue.main.async { done?() }
        }
    }
}

private func appendToLog(_ data: Data) {
    if let handle = try? FileHandle(forWritingTo: logURL) {
        handle.seekToEndOfFile()
        handle.write(data)
        try? handle.close()
    } else {
        try? data.write(to: logURL)
    }
}

extension String: @retroactive Error {}

extension Bundle {
    var version: String { object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?" }
}

// MARK: - Apple Podcasts library access

enum LibraryAccess { case ok, denied, missing, noAnswer }

/// Opens the Podcasts database the way podx will. macOS answers with EPERM until Podx has
/// Full Disk Access (or the user allowed "access data from other apps"); the open() can
/// also block while macOS shows its consent dialog, hence the timeout.
func checkLibraryAccess(timeout: TimeInterval = 60, _ done: @escaping (LibraryAccess) -> Void) {
    let path = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(
        "Library/Group Containers/243LU875E5.groups.com.apple.podcasts/Documents/MTLibrary.sqlite").path
    let lock = NSLock()
    var answered = false
    func answer(_ result: LibraryAccess) {
        lock.lock(); defer { lock.unlock() }
        guard !answered else { return }
        answered = true
        DispatchQueue.main.async { done(result) }
    }
    DispatchQueue.global().async {
        let fd = open(path, O_RDONLY)
        if fd >= 0 { close(fd); answer(.ok); return }
        switch errno {
        case EPERM, EACCES: answer(.denied)
        default: answer(.missing)
        }
    }
    DispatchQueue.global().asyncAfter(deadline: .now() + timeout) { answer(.noAnswer) }
}

// MARK: - App

@main
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    /// Sparkle: checks the GitHub feed once a day and on "Check for Updates…".
    private let updater = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: nil, userDriverDelegate: nil)
    private let server = ServerProcess()
    private var window: NSWindow!
    private var webView: WKWebView!
    private var pageURL: URL?
    private var popups: [NSWindow] = []
    private var terminating = false

    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.run()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        makeWindow()
        server.onExit = { [weak self] status in self?.serverExited(status) }
        startServer()
        NSApp.activate(ignoringOtherApps: true)
    }

    /// Runs once, after the main page first loads: a sheet begun on a window that has not
    /// drawn yet never appears.
    private var checkedAccessAtLaunch = false
    private func checkAccessAtLaunch() {
        guard !checkedAccessAtLaunch else { return }
        checkedAccessAtLaunch = true
        checkLibraryAccess { [weak self] result in
            appendToLog(Data("Apple Podcasts library access: \(result)\n".utf8))
            if result == .denied { self?.explainFullDiskAccess(onLaunch: true) }
        }
    }

    // MARK: Window

    private func makeWindow() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()   // the session token changes every launch
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 980, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Podx"
        window.minSize = NSSize(width: 560, height: 480)
        window.contentView = webView
        window.delegate = self
        window.setFrameAutosaveName("PodxMain")
        if !window.setFrameUsingName("PodxMain") { window.center() }
        window.makeKeyAndOrderFront(nil)
        showMessage("Starting Podx…", detail: nil, restart: false)
    }

    private func startServer() {
        server.start { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let url):
                self.pageURL = url
                self.webView.load(URLRequest(url: url))
            case .failure(let message):
                self.showMessage(message, detail: self.server.recentLog, restart: true)
            }
        }
    }

    private func serverExited(_ status: Int32) {
        guard !terminating else { return }
        if status == 0 {
            NSApp.terminate(nil)            // the page's Quit button stopped the service
        } else {
            pageURL = nil
            showMessage("The podx service stopped unexpectedly (exit \(status)).",
                        detail: server.recentLog, restart: true)
        }
    }

    /// A plain status page; "Restart" is a podx-app: link handled in decidePolicyFor.
    private func showMessage(_ title: String, detail: String?, restart: Bool) {
        func esc(_ s: String) -> String {
            s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
        }
        var body = "<h2>\(esc(title))</h2>"
        if restart {
            body += "<p><a href='podx-app:restart'>Restart the service</a> · <a href='podx-app:log'>Show the log</a></p>"
        }
        if let detail, !detail.isEmpty {
            body += "<pre>\(esc(String(detail.suffix(3000))))</pre>"
        }
        let html = """
        <!doctype html><meta charset=utf-8><style>
        :root { color-scheme: light dark; }
        body { font: 14px -apple-system, sans-serif; margin: 48px; color: CanvasText; background: Canvas; }
        h2 { font-weight: 600; } a { color: #2a6fdb; }
        pre { white-space: pre-wrap; font-size: 12px; opacity: .8; }
        </style><body>\(body)</body>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        NSApp.terminate(nil)
        return false
    }

    // MARK: Quitting

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if terminating { return .terminateNow }
        guard let url = pageURL, server.isRunning else { return finishTerminating() }
        // Ask before abandoning a job that is still running.
        var request = URLRequest(url: url.deletingQuery.appendingPathComponent("api/jobs"))
        request.timeoutInterval = 2
        if let token = url.tokenValue { request.setValue(token, forHTTPHeaderField: "X-Podx-Token") }
        URLSession.shared.dataTask(with: request) { data, _, _ in
            let jobs = (data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [[String: Any]]) ?? []
            let busy = jobs.contains { ["running", "queued"].contains($0["status"] as? String ?? "") }
            DispatchQueue.main.async {
                if busy {
                    let alert = NSAlert()
                    alert.messageText = "A job is still running"
                    alert.informativeText = "Quitting stops it. Files it already wrote are kept."
                    alert.addButton(withTitle: "Quit")
                    alert.addButton(withTitle: "Cancel")
                    self.present(alert) { response in
                        if response == .alertFirstButtonReturn {
                            self.finishTerminating()
                        } else {
                            NSApp.reply(toApplicationShouldTerminate: false)
                        }
                    }
                    return
                }
                self.finishTerminating()
            }
        }.resume()
        return .terminateLater
    }

    /// Stops the server, then lets the app quit. Always answers .terminateLater; the reply
    /// is posted asynchronously so it never arrives before that answer.
    @discardableResult
    private func finishTerminating() -> NSApplication.TerminateReply {
        terminating = true
        server.stop {
            DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) }
        }
        return .terminateLater
    }

    // MARK: Navigation

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.allow) }
        if url.scheme == "podx-app" {
            decisionHandler(.cancel)
            switch url.absoluteString {
            case "podx-app:restart":
                showMessage("Starting Podx…", detail: nil, restart: false)
                server.stop { [weak self] in self?.startServer() }
            case "podx-app:log": showLog(nil)
            default: break
            }
            return
        }
        if isLocal(url) || url.scheme == "about" || url.scheme == "data" {
            return decisionHandler(.allow)
        }
        // Anything else (a "Get a key" link, GitHub) belongs in the user's browser.
        NSWorkspace.shared.open(url)
        decisionHandler(.cancel)
    }

    private func isLocal(_ url: URL) -> Bool {
        url.scheme == "http" && url.host == "127.0.0.1" && url.port == pageURL?.port
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {}

    /// window.open() and target=_blank: transcripts open in a second Podx window,
    /// anything off this Mac in the browser.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard let url = action.request.url else { return nil }
        guard isLocal(url) else { NSWorkspace.shared.open(url); return nil }
        let child = WKWebView(frame: .zero, configuration: configuration)
        child.navigationDelegate = self
        child.uiDelegate = self
        let popup = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 820),
                             styleMask: [.titled, .closable, .miniaturizable, .resizable],
                             backing: .buffered, defer: false)
        popup.isReleasedWhenClosed = false
        popup.contentView = child
        popup.title = "Podx"
        popup.cascadeTopLeft(from: NSPoint(x: window.frame.minX + 30, y: window.frame.maxY - 30))
        popup.makeKeyAndOrderFront(nil)
        popups.append(popup)
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: popup, queue: .main) { [weak self] _ in
            self?.popups.removeAll { $0 === popup }
        }
        return child
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if webView === self.webView, let url = webView.url, isLocal(url) { checkAccessAtLaunch() }
        if let title = webView.title, !title.isEmpty, let host = webView.window, host !== window {
            host.title = title
        }
    }

    func webViewDidClose(_ webView: WKWebView) {
        webView.window?.close()
    }

    // MARK: JavaScript dialogs

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        present(alert, in: webView.window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        present(alert, in: webView.window) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        let alert = NSAlert()
        alert.messageText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        present(alert, in: webView.window) {
            completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil)
        }
    }

    // MARK: Full Disk Access

    private func explainFullDiskAccess(onLaunch: Bool) {
        let alert = NSAlert()
        alert.messageText = "Podx needs Full Disk Access"
        alert.informativeText = """
        Apple Podcasts keeps its transcripts in a folder macOS protects. To read them, \
        open System Settings › Privacy & Security › Full Disk Access, turn on Podx \
        (click + and choose Podx in Applications if it is not listed), then quit and reopen Podx.
        """
        alert.addButton(withTitle: "Open System Settings")
        alert.addButton(withTitle: onLaunch ? "Not Now" : "Cancel")
        present(alert) { response in
            if response == .alertFirstButtonReturn { NSWorkspace.shared.open(fullDiskAccessURL) }
        }
    }

    @objc private func checkAccess(_ sender: Any?) {
        checkLibraryAccess(timeout: 15) { [weak self] result in
            let alert = NSAlert()
            switch result {
            case .ok:
                alert.messageText = "Podx can read your Apple Podcasts library."
            case .denied:
                self?.explainFullDiskAccess(onLaunch: false)
                return
            case .missing:
                alert.messageText = "No Apple Podcasts library found"
                alert.informativeText = "Open the Podcasts app once, then try again."
            case .noAnswer:
                alert.messageText = "macOS did not answer"
                alert.informativeText = "If a permission dialog is open, answer it. Unlock the Mac if it is locked."
            }
            self?.present(alert)
        }
    }

    // MARK: Menu actions

    @objc private func reload(_ sender: Any?) {
        if let url = pageURL { webView.load(URLRequest(url: url)) }
    }

    @objc private func showLog(_ sender: Any?) {
        if FileManager.default.fileExists(atPath: logURL.path) {
            NSWorkspace.shared.activateFileViewerSelecting([logURL])
        }
    }

    @objc private func openRepo(_ sender: Any?) { NSWorkspace.shared.open(repoURL) }

    @objc private func openFullDiskAccess(_ sender: Any?) { NSWorkspace.shared.open(fullDiskAccessURL) }

    /// Puts a `podx` command in ~/.local/bin that runs this app's bundled copy.
    @objc private func installCommandLineTool(_ sender: Any?) {
        let bin = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/bin")
        let target = bin.appendingPathComponent("podx")
        let script = """
        #!/bin/sh
        # Installed by Podx.app: runs the copy of podx bundled with the app.
        export PYTHONDONTWRITEBYTECODE=1
        [ -n "$SSL_CERT_FILE" ] || [ ! -f /etc/ssl/cert.pem ] || export SSL_CERT_FILE=/etc/ssl/cert.pem
        exec "\(ServerProcess.python.path)" -I -B -m podx "$@"

        """
        let alert = NSAlert()
        if let existing = try? String(contentsOf: target, encoding: .utf8), existing == script {
            alert.messageText = "The podx command is already installed"
            alert.informativeText = target.path
            present(alert)
            return
        }
        alert.messageText = "Install the podx command?"
        var info = "Podx will write \(target.path), so you can run podx in Terminal."
        if FileManager.default.fileExists(atPath: target.path) || (try? target.checkResourceIsReachable()) == true
            || (try? FileManager.default.destinationOfSymbolicLink(atPath: target.path)) != nil {
            info += "\n\nA podx command is already there and will be replaced."
        }
        info += "\n\nIf Terminal then says \"command not found\", add ~/.local/bin to your PATH."
        alert.informativeText = info
        alert.addButton(withTitle: "Install")
        alert.addButton(withTitle: "Cancel")
        present(alert) { [weak self] response in
            guard response == .alertFirstButtonReturn else { return }
            do {
                try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
                try? FileManager.default.removeItem(at: target)
                try script.write(to: target, atomically: true, encoding: .utf8)
                try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: target.path)
            } catch {
                self?.present(NSAlert(error: error))
            }
        }
    }

    /// Shows an alert as a sheet on a Podx window, so it always appears with that window
    /// (a free-standing modal alert can end up off screen when the app launches in the
    /// background). Falls back to a modal alert only when no window is visible.
    private func present(_ alert: NSAlert, in host: NSWindow? = nil,
                         _ done: @escaping (NSApplication.ModalResponse) -> Void = { _ in }) {
        let target = host ?? window
        if let target, target.isVisible, target.attachedSheet == nil {
            target.makeKeyAndOrderFront(nil)
            alert.beginSheetModal(for: target, completionHandler: done)
        } else {
            done(alert.runModal())
        }
    }

    private func buildMenu() {
        let main = NSMenu()
        func submenu(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let holder = NSMenuItem()
            let menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            holder.submenu = menu
            main.addItem(holder)
            return menu
        }
        func item(_ title: String, _ action: Selector?, _ key: String = "", _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) -> NSMenuItem {
            let it = NSMenuItem(title: title, action: action, keyEquivalent: key)
            it.keyEquivalentModifierMask = mods
            it.target = target
            return it
        }
        let check = item("Check for Updates…", #selector(SPUStandardUpdaterController.checkForUpdates(_:)), target: updater)
        _ = submenu("Podx", [
            item("About Podx", #selector(NSApplication.orderFrontStandardAboutPanel(_:))),
            check,
            .separator(),
            item("Install Command Line Tool…", #selector(installCommandLineTool(_:)), target: self),
            .separator(),
            item("Hide Podx", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:))),
            .separator(),
            item("Quit Podx", #selector(NSApplication.terminate(_:)), "q"),
        ])
        _ = submenu("File", [
            item("Close Window", #selector(NSWindow.performClose(_:)), "w"),
        ])
        _ = submenu("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        _ = submenu("View", [
            item("Reload", #selector(reload(_:)), "r", target: self),
        ])
        let windowMenu = submenu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:))),
        ])
        _ = submenu("Help", [
            item("Podx on GitHub", #selector(openRepo(_:)), target: self),
            item("Check Apple Podcasts Access…", #selector(checkAccess(_:)), target: self),
            item("Open Full Disk Access Settings", #selector(openFullDiskAccess(_:)), target: self),
            item("Show Log in Finder", #selector(showLog(_:)), target: self),
        ])
        NSApp.mainMenu = main
        NSApp.windowsMenu = windowMenu
    }
}

extension URL {
    var deletingQuery: URL {
        var parts = URLComponents(url: self, resolvingAgainstBaseURL: false)!
        parts.query = nil
        return parts.url!
    }
    var tokenValue: String? {
        URLComponents(url: self, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "t" }?.value
    }
}
