// The gauge dashboard as a see-through overlay hanging from the top of the main screen.
// It shows the built export straight from disk (no web server) and keeps the collector running.
// Click the dashboard to tuck it away; click the tab (or press control-option-G) to bring it out.
import Carbon.HIToolbox
import Cocoa
import ServiceManagement
import WebKit
import SwiftUI

/// Serves the export folder to the page, so its relative fetches work without a server.
final class Export: NSObject, WKURLSchemeHandler {
    static let types = ["html": "text/html", "js": "text/javascript", "json": "application/json", "webp": "image/webp"]
    let root: URL
    init(_ root: URL) { self.root = root.standardizedFileURL }

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        let url = task.request.url!
        let file = root.appendingPathComponent(url.path).standardizedFileURL
        let source = url.path == "/telemetry.json" ? GaugeRuntime.snapshot : file
        let data = file.path.hasPrefix(root.path + "/") ? try? Data(contentsOf: source) : nil
        let headers = ["Content-Type": Self.types[file.pathExtension] ?? "application/octet-stream",
                       "Cache-Control": "no-store"]
        task.didReceive(HTTPURLResponse(url: url, statusCode: data == nil ? 404 : 200, httpVersion: "HTTP/1.1", headerFields: headers)!)
        task.didReceive(data ?? Data())
        task.didFinish()
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {}
}

/// AppKit keeps ordinary windows below the menu bar; this one hangs over it.
final class Overlay: NSPanel {
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}

/// Takes the click itself, so the page or label underneath never has to.
final class Button: NSView {
    var pressed: () -> Void = {}
    var clicked: ((NSPoint) -> Void)?
    override func mouseDown(with event: NSEvent) {
        if let clicked { clicked(convert(event.locationInWindow, from: nil)) } else { pressed() }
    }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? { frame.contains(point) ? self : nil }
}

final class Widget: NSObject, NSApplicationDelegate, WKNavigationDelegate, NSWindowDelegate {
    /// The picture's place (x, y, width, height) and its switches, as the build wrote them.
    var frame: [Double] = [0, 0, 2004, 750]
    var switches: [(String, NSRect)] = []
    var shape: CGFloat { CGFloat(frame[3] / frame[2]) }

    func readScene(_ export: URL) {
        guard let data = try? Data(contentsOf: export.appendingPathComponent("src/scene.json")),
              let scene = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let box = scene["box"] as? [Double] else { return }
        frame = box
        for toggle in scene["toggles"] as? [[String: Any]] ?? [] {
            guard let id = toggle["id"] as? String, let at = toggle["box"] as? [Double] else { continue }
            // Down to the foot of its name plate, 30 below the lever's box.
            switches.append((id, NSRect(x: at[0], y: at[1], width: at[2], height: at[3] + 40)))
        }
    }

    /// A click on a switch flips it; anywhere else tucks the dashboard away.
    func clicked(_ point: NSPoint, in size: NSSize) {
        let scale = frame[2] / Double(size.width)
        let spot = NSPoint(x: frame[0] + Double(point.x) * scale, y: frame[1] + Double(size.height - point.y) * scale)
        guard let hit = switches.first(where: { $0.1.contains(spot) }) else { return toggle() }
        flip(hit.0)
    }

    func flip(_ name: String) {
        guard ["eco", "boost"].contains(name), GaugeRuntime.accounts.contains("claude") else { return }
        let task = GaugeRuntime.process(["mode", name])
        task.terminationHandler = { [weak self] done in
            DispatchQueue.main.async {
                if done.terminationStatus != 0 { NSSound.beep() }
                self?.web.evaluateJavaScript("window.dispatchEvent(new Event('gauge-refresh'))")
            }
        }
        do { try task.run() } catch { NSSound.beep() }
    }

    static let sizes: [(String, CGFloat)] = [("Small", 900), ("Medium", 1350), ("Large", 1800)]
    let settings = UserDefaults.standard
    var panel: NSPanel!
    var tab: NSPanel!
    var hotKey: EventHotKeyRef?
    var web: WKWebView!
    var item: NSStatusItem!
    var awake: NSObjectProtocol?

    func applicationDidFinishLaunching(_ note: Notification) {
        settings.register(defaults: ["outWidth": 1350.0, "tucked": false])
        if GaugeRuntime.accounts.isEmpty || CommandLine.arguments.contains("--setup") {
            setUp()
        } else {
            startDashboard()
        }
    }

    var setupWindow: NSWindow?
    @objc func setUp() {
        if setupWindow == nil {
            let window = NSWindow(contentViewController: NSHostingController(rootView: SetupView(model: SetupModel(self))))
            window.title = "Set Up Gauges"
            window.styleMask = [.titled, .closable, .miniaturizable]
            window.isReleasedWhenClosed = false
            window.delegate = self
            window.center()
            setupWindow = window
        }
        panel?.orderOut(nil)
        tab?.orderOut(nil)
        setupWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
    func windowWillClose(_ notification: Notification) {
        setupWindow = nil
        if GaugeRuntime.accounts.isEmpty { NSApp.terminate(nil); return }
        if panel == nil { startDashboard() }
        else { show(); rebuildMenu() }
    }
    func finishSetup() {
        settings.set(false, forKey: "tucked")
        setupWindow?.close()
    }
    func startDashboard() {
        let export = GaugeRuntime.dashboard
        let config = WKWebViewConfiguration()
        config.setURLSchemeHandler(Export(export), forURLScheme: "gauges")
        // An overlay is never "active", and must be current the moment the screen is looked at.
        config.preferences.inactiveSchedulingPolicy = .none
        web = WKWebView(frame: .zero, configuration: config)
        web.setValue(false, forKey: "drawsBackground")
        if web.responds(to: NSSelectorFromString("_setWindowOcclusionDetectionEnabled:")) {
            web.setValue(false, forKey: "windowOcclusionDetectionEnabled")
        }
        web.navigationDelegate = self

        panel = overlay()
        let dashboard = NSView()
        let cover = Button()
        readScene(export)
        cover.clicked = { [weak self, weak cover] point in
            if let size = cover?.bounds.size { self?.clicked(point, in: size) }
        }
        for view in [web!, cover] {
            view.autoresizingMask = [.width, .height]
            dashboard.addSubview(view)
        }
        panel.contentView = dashboard

        tab = overlay()
        let handle = Button()
        handle.pressed = { [weak self] in self?.toggle() }
        handle.wantsLayer = true
        handle.layer?.backgroundColor = NSColor(red: 0.36, green: 0.09, blue: 0.11, alpha: 1).cgColor
        handle.layer?.borderColor = NSColor(red: 0.80, green: 0.68, blue: 0.55, alpha: 1).cgColor
        handle.layer?.borderWidth = 1
        handle.layer?.cornerRadius = 11
        handle.layer?.maskedCorners = [.layerMinXMinYCorner, .layerMaxXMinYCorner]  // square against the screen's edge
        let label = NSTextField(labelWithString: "GAUGES  ▾")
        label.font = .systemFont(ofSize: 11, weight: .semibold)
        label.textColor = NSColor(red: 0.93, green: 0.87, blue: 0.76, alpha: 1)
        label.sizeToFit()
        label.setFrameOrigin(NSPoint(x: (160 - label.frame.width) / 2, y: (24 - label.frame.height) / 2))
        handle.addSubview(label)
        tab.contentView = handle

        place()
        web.load(URLRequest(url: URL(string: "gauges://export/index.html?widget")!))
        show()
        listenForHotKey()

        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "⏲"
        rebuildMenu()

        // App Nap would slow the minute-by-minute refresh of a window nobody clicks on.
        awake = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep, reason: "live gauges")
        collect()
        Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in self?.collect() }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in self?.place() }
    }

    // Keep ownership of this process so Quit also stops background usage checks.
    var collector: Process?
    func collect() {
        guard collector?.isRunning != true, !GaugeRuntime.accounts.isEmpty else { return }
        let task = GaugeRuntime.process(["collector"])
        do {
            try task.run()
            collector = task
        } catch { NSLog("Could not start collector: %@", error.localizedDescription) }
    }

    func restartCollector() {
        if let task = collector, task.isRunning {
            task.terminationHandler = { [weak self] _ in
                DispatchQueue.main.async { self?.collect() }
            }
            task.terminate()
        } else { collect() }
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let task = collector, task.isRunning { task.terminate() }
    }

    func overlay() -> NSPanel {
        let window = Overlay(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 1)  // over the menu bar, under open menus
        window.hidesOnDeactivate = false
        window.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary]
        return window
    }

    /// Both hang centred from the very top edge of the screen.
    func place() {
        guard let screen = NSScreen.screens.first else { return }
        let width = min(CGFloat(settings.double(forKey: "outWidth")), screen.frame.width)
        let height = (width * shape).rounded()
        panel.setFrame(NSRect(x: screen.frame.midX - width / 2, y: screen.frame.maxY - height, width: width, height: height), display: true)
        tab.setFrame(NSRect(x: screen.frame.midX - 80, y: screen.frame.maxY - 24, width: 160, height: 24), display: true)
    }

    /// The dashboard, or the tab when it is tucked away.
    func show() {
        let tucked = settings.bool(forKey: "tucked")
        (tucked ? panel : tab).orderOut(nil)
        (tucked ? tab : panel).orderFrontRegardless()
    }

    /// Control-option-G from any app. A registered hot key needs no accessibility permission.
    func listenForHotKey() {
        var pressed = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in
            DispatchQueue.main.async { (NSApp.delegate as? Widget)?.toggle() }
            return noErr
        }, 1, &pressed, nil, nil)
        RegisterEventHotKey(UInt32(kVK_ANSI_G), UInt32(controlKey | optionKey), EventHotKeyID(signature: 0x47415547, id: 1),
                            GetApplicationEventTarget(), 0, &hotKey)
    }

    func rebuildMenu() {
        let menu = NSMenu()
        func add(_ title: String, _ action: Selector, on: Bool = false, tag: Int = 0) {
            let entry = NSMenuItem(title: title, action: action, keyEquivalent: "")
            entry.target = self
            entry.state = on ? .on : .off
            entry.tag = tag
            menu.addItem(entry)
        }
        add(settings.bool(forKey: "tucked") ? "Bring gauges out  ⌃⌥G" : "Tuck gauges away  ⌃⌥G", #selector(toggle))
        menu.addItem(.separator())
        for (index, size) in Self.sizes.enumerated() {
            add(size.0, #selector(resize(_:)), on: settings.double(forKey: "outWidth") == Double(size.1), tag: index)
        }
        menu.addItem(.separator())
        add("Set Up Gauges…", #selector(setUp))
        add("Open at login", #selector(atLogin), on: SMAppService.mainApp.status == .enabled)
        add("Quit", #selector(quit))
        item.menu = menu
    }

    @objc func toggle() {
        settings.set(!settings.bool(forKey: "tucked"), forKey: "tucked")
        show()
        rebuildMenu()
    }
    @objc func resize(_ sender: NSMenuItem) {
        settings.set(Double(Self.sizes[sender.tag].1), forKey: "outWidth")
        settings.set(false, forKey: "tucked")
        place()
        show()
        rebuildMenu()
    }
    @objc func atLogin() {
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() } else { try SMAppService.mainApp.register() }
        } catch { NSLog("open at login: \(error.localizedDescription)") }
        rebuildMenu()
    }
    @objc func quit() { NSApp.terminate(nil) }

    /// `--snapshot <file.png>`: save what the widget is showing, to check it without screen access.
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let args = CommandLine.arguments
        guard let flag = args.firstIndex(of: "--snapshot"), flag + 1 < args.count else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) {
            webView.takeSnapshot(with: nil) { image, _ in
                guard let data = image?.tiffRepresentation,
                      let png = NSBitmapImageRep(data: data)?.representation(using: .png, properties: [:]) else { return }
                try? png.write(to: URL(fileURLWithPath: args[flag + 1]))
                NSLog("snapshot saved, window %@", NSStringFromRect(self.panel.frame))
            }
        }
    }
}

@main
struct GaugeApplication {
    static func main() {
        let app = NSApplication.shared
        let widget = Widget()
        app.delegate = widget
        app.setActivationPolicy(.accessory)
        withExtendedLifetime(widget) { app.run() }
    }
}
