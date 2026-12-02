// indicator.swift - red "● REC mm:ss" menu-bar timer shown while VoiceDoc records.
//
//   build once:  swiftc -O swift/indicator.swift -o bin/vdindicator   (voicedoc doctor --build)
//   run:         bin/vdindicator <start_epoch> <mode label> <path to bin/voicedoc> <mic pid>
//
// Started by `voicedoc toggle` when recording starts; killed when recording stops.
// Clicking it opens a menu with "Stop recording" (runs `voicedoc stop`).
// Not an app bundle and needs no permissions: a plain process with a status item.

import AppKit

let args = CommandLine.arguments
let startEpoch = Double(args.count > 1 ? args[1] : "") ?? Date().timeIntervalSince1970
let modeLabel = args.count > 2 ? args[2] : "mic"
let voicedocPath = args.count > 3 ? args[3] : ""
let micPid = Int32(args.count > 4 ? args[4] : "") ?? 0

final class Indicator: NSObject {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    var timer: Timer?
    var stopping = false

    override init() {
        super.init()
        let menu = NSMenu()
        menu.addItem(withTitle: "VoiceDoc is recording (\(modeLabel))", action: nil, keyEquivalent: "")
        menu.addItem(NSMenuItem.separator())
        let stop = NSMenuItem(title: "Stop recording", action: #selector(stopRecording), keyEquivalent: "")
        stop.target = self
        menu.addItem(stop)
        item.menu = menu
        tick()
        timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in self?.tick() }
    }

    /// Redraw the elapsed time; warn if the recorder process died.
    func tick() {
        if stopping { return }
        if micPid > 0 && kill(micPid, 0) != 0 {
            show("⚠ VoiceDoc: recorder stopped", .systemOrange)
            return
        }
        let s = max(0, Int(Date().timeIntervalSince1970 - startEpoch))
        let text = s >= 3600
            ? String(format: "● REC %d:%02d:%02d", s / 3600, (s % 3600) / 60, s % 60)
            : String(format: "● REC %02d:%02d", s / 60, s % 60)
        show(text, .systemRed)
    }

    func show(_ text: String, _ color: NSColor) {
        item.button?.attributedTitle = NSAttributedString(string: text, attributes: [
            .foregroundColor: color,
            .font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .semibold),
        ])
    }

    /// Menu action: ask voicedoc to stop (it will also terminate this process).
    @objc func stopRecording() {
        guard !voicedocPath.isEmpty else { NSApp.terminate(nil); return }
        stopping = true
        show("Stopping…", .secondaryLabelColor)
        let p = Process()
        p.executableURL = URL(fileURLWithPath: voicedocPath)
        p.arguments = ["stop"]
        try? p.run()
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)   // no Dock icon, no app menu
let indicator = Indicator()
app.run()
