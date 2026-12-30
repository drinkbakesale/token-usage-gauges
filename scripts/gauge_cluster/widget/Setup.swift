import Cocoa
import ServiceManagement
import SwiftUI

enum GaugeRuntime {
    static let resources = Bundle.main.resourceURL!
    static let dashboard = resources.appendingPathComponent("dashboard")
    static let home = FileManager.default.homeDirectoryForCurrentUser
    static let state = home.appendingPathComponent(".local/state/gauge-telemetry")
    static let connections = state.appendingPathComponent("connections.json")
    static let snapshot = home.appendingPathComponent(".local/share/skeuoui-review/gauges/telemetry.json")
    static var accounts: [String] {
        guard let data = try? Data(contentsOf: connections),
              let names = try? JSONDecoder().decode([String].self, from: data),
              names.allSatisfy({ ["claude", "codex"].contains($0) }) else { return [] }
        return names
    }
    static func process(_ args: [String]) -> Process {
        let p = Process()
        p.currentDirectoryURL = resources
        if let python = Bundle.main.object(forInfoDictionaryKey: "GaugePython") as? String {
            p.executableURL = URL(fileURLWithPath: python)
            p.arguments = ["-E", "-s", "-B", "-m", "scripts.gauge_cluster.wizard"] + args
        } else {
            p.executableURL = resources.appendingPathComponent("GaugeHelper/GaugeHelper")
            p.arguments = args
        }
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = [home.path + "/.local/bin", "/opt/homebrew/bin", "/usr/local/bin",
                       "/usr/bin", "/bin", "/usr/sbin", "/sbin"].joined(separator: ":")
        p.environment = env
        p.standardInput = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        return p
    }
}

struct SetupReply: Decodable {
    var claude: String?
    var codex: String?
    var connected: [String]?
    var script: String?
    var error: String?
}

struct GaugeSample: Decodable {
    let generated_at: Double
    let gauges: [String: Reading]
    struct Reading: Decodable {
        let value: Double?
        let quality: String
    }
}

final class SetupModel: ObservableObject {
    @Published var states: [String: String] = [:]
    @Published var selected = Set<String>()
    @Published var busy = false
    @Published var error = ""
    @Published var testing = false
    @Published var login: Bool = false
    @Published var sample: GaugeSample?
    @Published var needsApproval = false
    @Published var waiting = false
    private var checked = false
    private var pendingLogin: String?
    private var since = Date()
    weak var widget: Widget?
    let names = ["claude", "codex"]
    var rows: [(String, String)] {
        var result: [(String, String)] = []
        if selected.contains("claude") {
            result += [("daily","Today"), ("weekly","Weekly"), ("tokens","Burn rate"),
                       ("controller","Builder / Session"), ("agents","Brainpower"), ("fable","Fable")]
        }
        if selected.contains("codex") { result.append(("astra","Astra · Codex")) }
        return result
    }
    init(_ widget: Widget) {
        self.widget = widget
        selected = Set(GaugeRuntime.accounts)
        login = [.enabled, .requiresApproval].contains(SMAppService.mainApp.status) || selected.isEmpty
    }

    func run(_ arguments: [String], done: @escaping (SetupReply) -> Void) {
        guard !busy else { return }
        busy = true
        error = ""
        let task = GaugeRuntime.process(arguments)
        let out = Pipe()
        task.standardOutput = out
        DispatchQueue.global(qos: .userInitiated).async {
            let result: SetupReply
            do {
                try task.run()
                let data = out.fileHandleForReading.readDataToEndOfFile()
                task.waitUntilExit()
                result = try JSONDecoder().decode(SetupReply.self, from: data)
            } catch {
                result = SetupReply(error: "Couldn’t run the setup helper. Reopen Gauge Widget from Applications.")
            }
            DispatchQueue.main.async {
                self.busy = false
                if let message = result.error {
                    self.error = message
                    return
                }
                done(result)
            }
        }
    }

    func check() {
        guard !testing else { return }
        run(["status"]) { reply in
            let start = !self.checked && self.selected.isEmpty
            let previous = self.states
            self.states = ["claude": reply.claude ?? "unknown", "codex": reply.codex ?? "unknown"]
            for name in self.names {
                if self.states[name] == "ready" {
                    if start || self.pendingLogin == name || (self.checked && previous[name] != "ready") {
                        self.selected.insert(name)
                        if self.pendingLogin == name { self.pendingLogin = nil }
                    }
                } else { self.selected.remove(name) }
            }
            self.checked = true
        }
    }

    func launch(_ args: [String]) {
        run(args) { reply in
            guard let path = reply.script, NSWorkspace.shared.open(URL(fileURLWithPath: path)) else {
                self.error = "Couldn’t open Terminal. Sign in with the command line, then check again."
                return
            }
            if args.first == "login" { self.pendingLogin = args.last }
        }
    }

    func apply() {
        let chosen = names.filter { selected.contains($0) }
        run(["connect"] + chosen) { _ in
            self.configureLogin()
            self.testing = true
            self.since = Date()
            self.sample = nil
            self.waiting = true
            self.widget?.restartCollector()
        }
    }

    func configureLogin() {
        let service = SMAppService.mainApp
        do {
            if login && ![.enabled, .requiresApproval].contains(service.status) {
                try service.register()
            } else if !login && [.enabled, .requiresApproval].contains(service.status) {
                try service.unregister()
            }
            needsApproval = service.status == .requiresApproval
        } catch {
            self.error = "Couldn’t change Open at login. Move the app to Applications and try the ⏲ menu."
        }
    }

    func refresh() {
        guard testing else { return }
        if let data = try? Data(contentsOf: GaugeRuntime.snapshot),
           let next = try? JSONDecoder().decode(GaugeSample.self, from: data),
           next.generated_at >= since.timeIntervalSince1970,
           Date().timeIntervalSince1970 - next.generated_at < 900 {
            sample = next
            waiting = false
        } else if Date().timeIntervalSince(since) > 20 {
            waiting = false
            sample = nil
        }
    }

    func reading(_ id: String) -> (String, Bool) {
        guard let r = sample?.gauges[id] else { return (waiting ? "Checking…" : "Waiting for data", false) }
        if r.quality == "ok", let value = r.value {
            if id == "tokens" || id == "controller" { return (String(format: "%.2f×", value), true) }
            if id == "agents" { return ("\(Int(value.rounded())) / 100", true) }
            return ("\(Int(max(0, 100 - value).rounded()))% left", true)
        }
        if r.quality == "warming" { return ("Learning your pace", false) }
        if r.quality == "stale" { return ("Waiting for an update", false) }
        if id == "controller" { return ("Needs build history", false) }
        if id == "fable" { return ("No Fable limit reported", false) }
        if id == "astra" { return ("No Codex limit reported", false) }
        return ("Waiting for activity", false)
    }
}

struct ContinueStyle: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(.body.weight(.semibold)).foregroundStyle(.white)
            .padding(.horizontal, 15).padding(.vertical, 8)
            .background(Color(red: 0.10, green: 0.33, blue: 0.68), in: RoundedRectangle(cornerRadius: 7))
            .opacity(enabled ? (configuration.isPressed ? 0.75 : 1) : 0.45)
    }
}

struct SetupView: View {
    @ObservedObject var model: SetupModel
    @State private var confirmDisconnect = false
    private let timer = Timer.publish(every: 2, on: .main, in: .common).autoconnect()
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let picture = NSImage(contentsOf: GaugeRuntime.resources.appendingPathComponent("dashboard.png")) {
                Image(nsImage: picture).resizable().scaledToFit().frame(height: 120)
                    .frame(maxWidth: .infinity).padding(.bottom, 8)
                    .background(Color(red: 20/255, green: 17/255, blue: 15/255))
                    .padding(.horizontal, -24).padding(.top, -24)
                    .accessibilityHidden(true)
            }
            if model.testing { results } else { accounts }
            if !model.error.isEmpty {
                Text(model.error).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
            Divider()
            HStack {
                if model.testing {
                    SwiftUI.Button("Back") { model.testing = false; model.check() }
                    Spacer()
                    SwiftUI.Button("Show gauges") { model.widget?.finishSetup() }
                        .buttonStyle(ContinueStyle()).keyboardShortcut(.defaultAction)
                } else {
                    SwiftUI.Button("Check again") { model.check() }
                    if !GaugeRuntime.accounts.isEmpty {
                        SwiftUI.Button("Disconnect…") { confirmDisconnect = true }
                            .alert("Disconnect all accounts?", isPresented: $confirmDisconnect) {
                                SwiftUI.Button("Cancel", role: .cancel) {}
                                SwiftUI.Button("Disconnect", role: .destructive) {
                                    model.run(["disconnect"]) { _ in
                                        model.login = false
                                        model.configureLogin()
                                        NSApp.terminate(nil)
                                    }
                                }
                            } message: { Text("Restore your Claude status line and any active ECO or BOOST settings, stop monitoring and quit. Local history stays on this Mac.") }
                    }
                    Spacer()
                    if model.busy { ProgressView().controlSize(.small) }
                    SwiftUI.Button("Connect and check") { model.apply() }
                        .buttonStyle(ContinueStyle()).keyboardShortcut(.defaultAction).disabled(model.selected.isEmpty)
                }
            }.controlSize(.large)
        }
        .padding(24).frame(width: 552, height: 596, alignment: .topLeading)
        .disabled(model.busy)
        .onChange(of: model.busy) { _, busy in model.widget?.setupWindow?.standardWindowButton(.closeButton)?.isEnabled = !busy }
        .onAppear { model.check() }
        .onReceive(timer) { _ in model.refresh() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            if !model.states.isEmpty && !model.testing { model.check() }
        }
    }

    @ViewBuilder var accounts: some View {
        Text("Connect your accounts").font(.title.bold())
        Text(model.states.values.contains("missing") || model.states.values.contains("login")
             ? "Install or sign in with the tools you use, then choose Check again. You can connect just one account."
             : "Choose one or both. Gauge Widget uses your existing sign-ins and never asks for an API key.")
            .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        VStack(spacing: 0) {
            account("claude", "Claude Code", "Daily and weekly allowance, pace and activity",
                    "https://code.claude.com/docs/en/quickstart")
            Divider()
            account("codex", "Codex", "Astra usage bar", "https://developers.openai.com/codex/cli/")
        }.background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 12))
        Toggle("Open Gauge Widget when I log in", isOn: $model.login)
        Text(model.selected.contains("claude")
             ? "Allow the widget to read local Claude usage logs and add a usage check to your status line. It keeps your current command and checks account limits every five minutes."
             : "Codex updates the Astra bar every five minutes. Connect Claude Code for the other gauges.")
            .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }

    func account(_ id: String, _ title: String, _ detail: String, _ url: String) -> some View {
        let state = model.states[id] ?? "checking"
        return HStack(spacing: 12) {
            Toggle("", isOn: Binding(get: { model.selected.contains(id) }, set: { value in
                if value { model.selected.insert(id) } else { model.selected.remove(id) }
            })).labelsHidden().accessibilityLabel(title).disabled(state != "ready")
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.headline)
                Text(detail).font(.callout).foregroundStyle(.secondary)
            }
            Spacer()
            switch state {
            case "missing": Link("Install ↗", destination: URL(string: url)!)
            case "ready": Label { Text("Signed in") } icon: { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green) }
            case "checking": Text("Checking…").foregroundStyle(.secondary)
            default: SwiftUI.Button("Sign in") { model.launch(["login", id]) }
            }
        }.padding(15)
    }

    @ViewBuilder var results: some View {
        Text(model.waiting ? "Checking your gauges" : "Your gauge readings").font(.title.bold())
        VStack(spacing: 8) {
            ForEach(model.rows, id: \.0) { row in
                let info = model.reading(row.0)
                HStack {
                    Image(systemName: info.1 ? "checkmark.circle.fill" : "clock")
                        .foregroundStyle(info.1 ? Color.green : Color.secondary)
                    Text(row.1)
                    Spacer()
                    Text(info.0).monospacedDigit().foregroundStyle(.secondary)
                }
            }
        }
        if !model.waiting && model.sample == nil {
            Text("Still waiting for the collector. If another copy of Gauge Widget is running, quit it and try again.")
                .foregroundStyle(.secondary)
        } else if !model.waiting && model.selected.contains("claude") && model.sample?.gauges["weekly"]?.quality != "ok" {
            HStack {
                Text("Start a fresh Claude Code session for weekly usage. The widget checks every minute.")
                    .fixedSize(horizontal: false, vertical: true)
                SwiftUI.Button("Open Claude") { model.launch(["session"]) }
            }
        } else {
            Text("Press Control–Option–G to hide or show your gauges. Change accounts any time from the ⏲ menu.")
                .foregroundStyle(.secondary)
        }
        if model.needsApproval {
            SwiftUI.Button("Approve Open at login in System Settings") { SMAppService.openSystemSettingsLoginItems() }
        }
    }
}
