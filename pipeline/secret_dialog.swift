// secret-dialog: a native masked paste dialog for claude-secrets.
//
// Usage: secret-dialog <title> <message> <timeoutSeconds> [--selftest]
//
// Prints the value to stdout, with no newline, and exits 0. The value is
// what the user typed (Store) or the clipboard text (Store from clipboard).
// Exit 3: the user cancelled, or stored an empty value.
// Exit 4: the dialog timed out.
//
// The value goes to stdout only. The caller (pipeline/dialog.py) reads it
// through a pipe and never prints it.
//
// Why a clipboard button: a process started from a detached terminal
// multiplexer cannot take keyboard focus by itself (measured 30 Nov 2026:
// active=false key=false, for an alert and for a non-activating panel).
// A button needs only a mouse click, so the dialog works without focus.
//
// --selftest opens the same dialog, prints whether it took keyboard focus,
// and closes after one second. It never reads the field or the clipboard.

import AppKit

let args = CommandLine.arguments
let title = args.count > 1 ? args[1] : "Claude Secrets"
let message = args.count > 2 ? args[2] : ""
let timeout = args.count > 3 ? (Double(args[3]) ?? 120) : 120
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
let deadline = Timer(timeInterval: selftest ? 1.0 : timeout, repeats: false) { _ in
    if selftest {
        let w = alert.window
        let focused = w.firstResponder === field.currentEditor() || w.firstResponder === field
        print("active=\(app.isActive) key=\(w.isKeyWindow) field_focused=\(focused)")
    }
    timedOut = true
    app.abortModal()
}
RunLoop.main.add(deadline, forMode: .common)

app.activate(ignoringOtherApps: true)
alert.window.makeKeyAndOrderFront(nil)
let response = alert.runModal()

if selftest { exit(0) }
if timedOut { exit(4) }
var value = ""
if response == .alertFirstButtonReturn {
    value = field.stringValue
} else if response == .alertSecondButtonReturn {
    value = NSPasteboard.general.string(forType: .string) ?? ""
}
value = value.trimmingCharacters(in: .whitespacesAndNewlines)
if value.isEmpty { exit(3) }
FileHandle.standardOutput.write(value.data(using: .utf8)!)
exit(0)
