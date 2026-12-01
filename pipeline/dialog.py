"""Dialog helpers.

prompt_secret opens a native masked paste dialog (secret_dialog.swift, built
once with swiftc and cached). The value the user types flows from the helper's
stdout into the caller via subprocess.run(capture_output) and is never echoed
to this process's own stdout. The caller pipes the value to wherever it should
land (keychain, exec env) without printing it.

Why not osascript: endpoint security tools stop `display dialog ... with
hidden answer`, because malware uses that form to ask for a password. Seen on
30 Nov 2026: every prompt on a managed Mac ended with signal 9 and no dialog.
The osascript form stays only as the fallback for a Mac with no Swift
compiler.
"""

import hashlib
import os
import shutil
import subprocess
from pathlib import Path


class DialogCancelled(Exception):
    """User clicked Cancel or dismissed the dialog."""


class DialogTimedOut(Exception):
    """Dialog auto-dismissed after the timeout."""


_HELPER_SRC = Path(__file__).with_name("secret_dialog.swift")


def _helper_path() -> Path | None:
    """Return the built dialog helper, building it on first use.

    The binary is cached by the hash of its source, so an updated source
    builds a new binary. Returns None when no Swift compiler is installed.
    """
    if shutil.which("swiftc") is None:
        return None
    data = Path(
        os.environ.get("CLAUDE_PLUGIN_DATA")
        or Path.home() / ".claude/plugins/data/claude-secrets"
    )
    digest = hashlib.sha256(_HELPER_SRC.read_bytes()).hexdigest()[:12]
    helper = data / "bin" / f"secret-dialog-{digest}"
    if helper.exists():
        return helper
    helper.parent.mkdir(parents=True, exist_ok=True)
    tmp = helper.with_name(f"{helper.name}.{os.getpid()}.tmp")
    build = subprocess.run(
        ["swiftc", "-O", str(_HELPER_SRC), "-o", str(tmp)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if build.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"dialog helper build failed: {build.stderr.strip()[-300:]}")
    os.replace(tmp, helper)
    return helper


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
    helper = _helper_path()
    if helper is None:
        return _prompt_secret_osascript(name, timeout_sec=timeout_sec)

    result = subprocess.run(
        [
            str(helper),
            f"Claude Secrets: {name}",
            "Copy the value, then click Store from clipboard.\n"
            "Or click the field, paste, and click Store.",
            str(timeout_sec),
        ],
        capture_output=True,
        text=True,
        timeout=timeout_sec + 15,
    )
    if result.returncode == 3:
        raise DialogCancelled()
    if result.returncode == 4:
        raise DialogTimedOut()
    if result.returncode != 0:
        raise RuntimeError(_failure("dialog helper", result))

    value = result.stdout.strip()
    if not value:
        raise DialogCancelled()
    return value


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
