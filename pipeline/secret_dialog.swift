// secret-dialog: a native masked paste dialog for claude-secrets.
//
// Usage: secret-dialog <title> <message> <timeoutSeconds> <resultPipe> [--selftest]
//
// It runs as an app bundle started with `open`, because only an app started
// through the system launcher gets the keyboard. Measured 30 Nov 2026 from a
// session under tmux: run directly, active=false key=false, and a person
// could not type in it; started with `open`, active=true key=true.
//
// An app started with `open` has no stdout the caller can read, so the
// result goes to <resultPipe>, a named pipe the caller made in a private
// directory. First the line "P<pid>", when the window is up. Then one
// record: a status letter, the byte length, a newline, then the value.
//   S  stored: the value is what the user typed (Store) or the clipboard
//      text (Store from clipboard)
//   C  cancelled, or stored an empty value
//   T  timed out
// The value goes to the pipe only: not to a file, a command line or stdout.
//
// --selftest opens the same dialog, reports whether it took the keyboard
// and whether Cmd-A reaches the field, and closes after two seconds. It
// never reads the clipboard.

import AppKit

let args = CommandLine.arguments
let title = args.count > 1 ? args[1] : "Claude Secrets"
let message = args.count > 2 ? args[2] : ""
let timeout = args.count > 3 ? (Double(args[3]) ?? 120) : 120
let resultPipe = args.count > 4 ? args[4] : ""

func answer(_ status: String, _ value: String = "") -> Never {
    let body = value.data(using: .utf8) ?? Data()
    var record = "\(status)\(body.count)\n".data(using: .utf8)!
    record.append(body)
    if let pipe = FileHandle(forWritingAtPath: resultPipe) {
        pipe.write(record)
        pipe.closeFile()
    }
    exit(0)
}
let selftest = args.contains("--selftest")

let app = NSApplication.shared
// .accessory: a window that can take the keyboard, with no Dock icon.
app.setActivationPolicy(.accessory)

// A process with no Edit menu drops Cmd-V, Cmd-A and Cmd-X before they reach
// the field. This menu is never shown; it only routes the key equivalents.
let mainMenu = NSMenu()
let editItem = NSMenuItem()
let editMenu = NSMenu(title: "Edit")
editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
editItem.submenu = editMenu
mainMenu.addItem(editItem)
app.mainMenu = mainMenu

let alert = NSAlert()
alert.messageText = title
alert.informativeText = message
alert.addButton(withTitle: "Store")
alert.addButton(withTitle: "Store from clipboard")
alert.addButton(withTitle: "Cancel")
let field = NSSecureTextField(frame: NSRect(x: 0, y: 0, width: 420, height: 24))
alert.accessoryView = field
alert.window.initialFirstResponder = field
alert.window.level = .floating

var timedOut = false
// .common: the timer must fire while the alert runs its modal loop.
let deadline = Timer(timeInterval: selftest ? 2.0 : timeout, repeats: false) { _ in
    if selftest {
        let w = alert.window
        field.stringValue = "selftest"
        let cmdA = NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: .command, timestamp: 0,
            windowNumber: w.windowNumber, context: nil, characters: "a",
            charactersIgnoringModifiers: "a", isARepeat: false, keyCode: 0)
        let menuKeys = cmdA.map { mainMenu.performKeyEquivalent(with: $0) } ?? false
        answer("S", "active=\(app.isActive) key=\(w.isKeyWindow) menu_keys=\(menuKeys)")
    }
    timedOut = true
    app.abortModal()
}
RunLoop.main.add(deadline, forMode: .common)

// When the app comes to the front, the dialog takes the keyboard.
NotificationCenter.default.addObserver(
    forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main
) { _ in
    alert.window.makeKeyAndOrderFront(nil)
    alert.window.makeFirstResponder(field)
}
app.activate(ignoringOtherApps: true)
alert.window.makeKeyAndOrderFront(nil)
// Tell the caller which process this is. macOS does not let an app take the
// keyboard from the app the person is typing in, but System Events can bring
// a named process to the front, and the caller asks it to.
if let pipe = FileHandle(forWritingAtPath: resultPipe) {
    pipe.write("P\(getpid())\n".data(using: .utf8)!)
    pipe.closeFile()
}
let response = alert.runModal()

if timedOut { answer("T") }
var value = ""
if response == .alertFirstButtonReturn {
    value = field.stringValue
} else if response == .alertSecondButtonReturn {
    value = NSPasteboard.general.string(forType: .string) ?? ""
}
value = value.trimmingCharacters(in: .whitespacesAndNewlines)
if value.isEmpty { answer("C") }
answer("S", value)
