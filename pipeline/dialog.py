"""Dialog helpers.

prompt_secret opens a native masked paste dialog (secret_dialog.swift, built
once with swiftc into an app bundle and cached, started with `open` so that it
gets the keyboard). The value the user types flows from the helper
through a named pipe into this process and is never echoed to this process's
own stdout. The caller pipes the value to wherever it should
land (keychain, exec env) without printing it.

Why not osascript: endpoint security tools stop `display dialog ... with
hidden answer`, because malware uses that form to ask for a password. Seen on
30 Nov 2026: every prompt on a managed Mac ended with signal 9 and no dialog.
The osascript form stays only as the fallback for a Mac with no Swift
compiler.
"""

import hashlib
import os
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


class DialogCancelled(Exception):
    """User clicked Cancel or dismissed the dialog."""


class DialogTimedOut(Exception):
    """Dialog auto-dismissed after the timeout."""


_HELPER_SRC = Path(__file__).with_name("secret_dialog.swift")

_INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>secret-dialog</string>
<key>CFBundleIdentifier</key><string>dev.claude-secrets.dialog</string>
<key>CFBundleName</key><string>Claude Secrets</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
</dict></plist>
"""


def _helper_app() -> Path | None:
    """Return the built dialog app bundle, building it on first use.

    It is an app bundle because only an app started with `open` gets the
    keyboard (see secret_dialog.swift). The bundle is cached by the hash of
    its sources, so an updated source builds a new one. Returns None when no
    Swift compiler is installed.
    """
    if shutil.which("swiftc") is None:
        return None
    data = Path(
        os.environ.get("CLAUDE_PLUGIN_DATA")
        or Path.home() / ".claude/plugins/data/claude-secrets"
    )
    digest = hashlib.sha256(_HELPER_SRC.read_bytes() + _INFO_PLIST.encode()).hexdigest()[:12]
    app = data / "bin" / f"SecretDialog-{digest}.app"
    if app.exists():
        return app
    tmp = app.with_name(f"{app.name}.{os.getpid()}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "Contents/MacOS").mkdir(parents=True)
    (tmp / "Contents/Info.plist").write_text(_INFO_PLIST)
    build = subprocess.run(
        ["swiftc", "-O", str(_HELPER_SRC), "-o", str(tmp / "Contents/MacOS/secret-dialog")],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if build.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"dialog helper build failed: {build.stderr.strip()[-300:]}")
    # Ad-hoc signature for the bundle. The linker already signed the binary,
    # so a failure here is not fatal.
    subprocess.run(["codesign", "-s", "-", "-f", str(tmp)], capture_output=True, timeout=60)
    try:
        os.replace(tmp, app)
    except OSError:
        # Another process built it first.
        shutil.rmtree(tmp, ignore_errors=True)
    # Builds of older sources are never used again.
    for old in app.parent.iterdir():
        if old != app and old.name.startswith(("SecretDialog-", "secret-dialog-")) \
                and not old.name.endswith(".tmp"):
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
            else:
                old.unlink(missing_ok=True)
    return app


def _run_helper(app: Path, title: str, message: str, timeout_sec: int, *extra: str) -> tuple[str, str]:
    """Start the dialog app and return (status letter, value).

    The answer comes back through a named pipe in a private directory, so the
    value is never in a file, on a command line or on this process's stdout.
    """
    workdir = tempfile.mkdtemp(prefix="claude-secrets-")
    pipe_path = os.path.join(workdir, "answer")
    os.mkfifo(pipe_path, 0o600)
    # O_RDWR: this process also holds a write end, so the read end never
    # reports end-of-file before the app has opened the pipe.
    fd = os.open(pipe_path, os.O_RDWR | os.O_NONBLOCK)
    try:
        started = subprocess.run(
            ["open", "-n", str(app), "--args", title, message, str(timeout_sec), pipe_path, *extra],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if started.returncode != 0:
            raise RuntimeError(f"dialog app did not start: {started.stderr.strip()[:300]}")

        deadline = time.monotonic() + timeout_sec + 20
        buf = b""
        need = None
        while True:
            if need is None and b"\n" in buf:
                header, buf = buf.split(b"\n", 1)
                if header[:1] == b"P":
                    _bring_to_front(int(header[1:]))
                    continue
                status, need = header[:1].decode(), int(header[1:] or 0)
            if need is not None and len(buf) >= need:
                return status, buf[:need].decode("utf-8", "replace")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    "the dialog did not answer. It may not have opened: a "
                    "security tool on this Mac may have blocked it."
                )
            if select.select([fd], [], [], min(remaining, 1.0))[0]:
                buf += os.read(fd, 65536)
    finally:
        os.close(fd)
        shutil.rmtree(workdir, ignore_errors=True)


def _bring_to_front(pid: int) -> None:
    """Ask System Events to give the dialog the keyboard. Best effort.

    macOS does not let a new app take the keyboard from the app the person is
    typing in (measured 30 Nov 2026: active=false key=false after `open`,
    active=true key=true after this call). If the call fails, the person
    clicks the dialog first.
    """
    try:
        subprocess.Popen(
            ["osascript", "-e",
             f'tell application "System Events" to set frontmost of '
             f"(first process whose unix id is {pid}) to true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def prompt_secret(name: str, *, timeout_sec: int = 120) -> str:
    """Open a masked paste dialog. Returns the value the user typed.

    Args:
        name: Name displayed in the dialog (e.g., "STRIPE_KEY").
        timeout_sec: Auto-cancel after this many seconds.

    Raises:
        DialogCancelled: User clicked Cancel.
        DialogTimedOut: Dialog timed out before user submitted.
        RuntimeError: The dialog failed for some other reason.
    """
    app = _helper_app()
    if app is None:
        return _prompt_secret_osascript(name, timeout_sec=timeout_sec)

    status, value = _run_helper(
        app,
        f"Claude Secrets: {name}",
        "Paste the value and click Store.\n"
        "Or copy the value and click Store from clipboard.",
        timeout_sec,
    )
    if status == "T":
        raise DialogTimedOut()
    value = value.strip()
    if status != "S" or not value:
        raise DialogCancelled()
    return value


def selftest() -> str:
    """Open the dialog for one second and report whether it took the keyboard."""
    app = _helper_app()
    if app is None:
        return "no Swift compiler: the osascript dialog is in use"
    return _run_helper(app, "Claude Secrets self-test", "Closes in two seconds. Ignore.", 5, "--selftest")[1]


def _failure(what: str, result: subprocess.CompletedProcess) -> str:
    """Say why a dialog process failed. A signal means something stopped it."""
    if result.returncode < 0:
        return (
            f"{what} was stopped by signal {-result.returncode} before it "
            "returned. A security tool on this Mac may have blocked it."
        )
    return f"{what} failed (exit {result.returncode}): {result.stderr.strip()[:300]}"


def _prompt_secret_osascript(name: str, *, timeout_sec: int = 120) -> str:
    """The fallback for a Mac with no Swift compiler: osascript hidden answer."""
    # Use multiple -e flags (canonical osascript multi-line pattern).
    # Backslash continuations inside a single -e string fail with
    # syntax error -2741.
    lines = [
        'tell application "System Events" to activate',
        'try',
        f'    set dlg to display dialog "Paste value for {name}:" with title "Claude Secrets" default answer "" with hidden answer buttons {{"Cancel", "Store"}} default button "Store" cancel button "Cancel" giving up after {timeout_sec}',
        '    if gave up of dlg is true then',
        '        return "::TIMEOUT::"',
        '    end if',
        '    return text returned of dlg',
        'on error errMsg number errNum',
        '    if errNum is -128 then',
        '        return "::CANCELLED::"',
        '    end if',
        '    error errMsg number errNum',
        'end try',
    ]
    cmd = ["osascript"]
    for line in lines:
        cmd.extend(["-e", line])

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_sec + 5,
    )

    if result.returncode != 0:
        raise RuntimeError(_failure("osascript", result))

    value = result.stdout.strip()

    if value == "::CANCELLED::":
        raise DialogCancelled()
    if value == "::TIMEOUT::":
        raise DialogTimedOut()

    # Empty value with no cancel/timeout marker is treated as cancellation.
    if not value:
        raise DialogCancelled()

    return value


def confirm(message: str, *, default: str = "Cancel") -> bool:
    """Pop a yes/no dialog. Returns True if user clicked OK.

    Used for destructive actions like rotate / rm.
    """
    lines = [
        'tell application "System Events" to activate',
        'try',
        f'    display dialog "{message}" with title "Claude Secrets" buttons {{"Cancel", "OK"}} default button "{default}" cancel button "Cancel" giving up after 60',
        '    return "OK"',
        'on error number -128',
        '    return "CANCEL"',
        'end try',
    ]
    cmd = ["osascript"]
    for line in lines:
        cmd.extend(["-e", line])
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=65)
    return result.stdout.strip() == "OK"
