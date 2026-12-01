"""claude-secrets — CLI entry point.

Subcommands:
    prompt <NAME>            Pop dialog, store value, return JSON status.
    list [WORD]              List secret names + metadata (never values).
    rm <NAME>                Delete a secret.
    rotate <NAME>            Pop dialog, overwrite existing value.
    run --inject N=V ... -- CMD ...
                             Exec CMD with secrets injected as env vars,
                             return sanitized stdout/stderr.
    status                   Show config state + keychain reachability.

Every subcommand emits JSON on stdout when invoked with --json (the
default mode when Claude calls it). Values are NEVER in the output.

Each subcommand exits 0 on success, non-zero on failure.
"""

import argparse
import json
import sys
from pathlib import Path

# Make absolute imports work whether invoked as module or script
if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from pipeline import audit, dialog, runner, store
    from pipeline.dialog import DialogCancelled, DialogTimedOut
else:
    from . import audit, dialog, runner, store
    from .dialog import DialogCancelled, DialogTimedOut


def _emit(payload: dict) -> None:
    """Emit a JSON line and exit successfully."""
    print(json.dumps(payload))


def _emit_err(message: str, *, exit_code: int = 1) -> None:
    """Emit an error JSON and exit non-zero."""
    print(json.dumps({"status": "error", "error": message}))
    sys.exit(exit_code)


def cmd_prompt(args):
    """Pop dialog, store, return status."""
    try:
        value = dialog.prompt_secret(args.name, timeout_sec=args.timeout)
    except DialogCancelled:
        audit.log("prompt_cancelled", args.name)
        _emit({"status": "cancelled", "name": args.name})
        return
    except DialogTimedOut:
        audit.log("prompt_timeout", args.name)
        _emit({"status": "timeout", "name": args.name})
        return
    except RuntimeError as e:
        audit.log("prompt_failed", args.name, context=str(e))
        _emit_err(f"dialog failed: {e}")
        return

    try:
        store.set_secret(args.name, value, description=args.description or "")
        audit.log("prompt_stored", args.name)
        _emit({"status": "ok", "name": args.name, "action": "stored"})
    except Exception as e:
        audit.log("prompt_store_failed", args.name, context=str(e))
        _emit_err(f"failed to store: {e}")


def _matching(word: str, secrets: list[dict]) -> list[dict]:
    """Secrets whose name or description holds every part of word, any case.

    Parts are split on spaces, "_" and "-", so "openai admin" and
    "OPENAI_ADMIN" both find OPENAI_ADMIN_KEY_COFRAME_B64.
    """
    parts = [p for p in word.lower().replace("_", " ").replace("-", " ").split() if p]
    out = []
    for sec in secrets:
        hay = (sec["name"] + " " + (sec.get("description") or "")).lower()
        if all(p in hay for p in parts):
            out.append(sec)
    return out


def cmd_list(args):
    """List names + metadata. Never values."""
    secrets = store.list_secrets()
    word = " ".join(getattr(args, "search", None) or [])
    if word:
        secrets = _matching(word, secrets)
    _emit({"status": "ok", "secrets": secrets})


def cmd_get(args):
    """There is no read path. Say what to do in its place."""
    _emit_err(
        "there is no get: a value is never printed. To USE a stored secret, run "
        f"`claude-secrets run --inject {args.name or 'NAME'}=VAR -- bash -c '... $VAR ...'`. "
        "To see what is stored, run `claude-secrets list [word]`.",
        exit_code=2,
    )


def cmd_rm(args):
    """Delete a secret."""
    existed = store.delete_secret(args.name)
    audit.log("rm", args.name, exit_code=0 if existed else 1)
    if existed:
        _emit({"status": "ok", "name": args.name, "action": "deleted"})
    else:
        _emit({"status": "ok", "name": args.name, "action": "not_found"})


def cmd_rotate(args):
    """Replace a secret's value (same as prompt, but warns if missing)."""
    if not store.exists(args.name) and not args.force:
        _emit_err(
            f"'{args.name}' does not exist; use prompt to create, or --force"
        )
        return
    # Reuse prompt flow
    cmd_prompt(args)


def cmd_run(args):
    """Exec command with secrets injected; return sanitized output."""
    injections: list[tuple[str, str]] = []
    for inj in args.inject:
        if "=" not in inj:
            _emit_err(f"--inject expects NAME=ENV_VAR, got: {inj}")
            return
        name, env_var = inj.split("=", 1)
        injections.append((name.strip(), env_var.strip()))

    if not args.cmd:
        _emit_err("no command provided after --")
        return

    # Footgun detection: argv is exec'd directly, no shell. If user wrote
    # literal "$VAR" references for an injected var and there's no
    # `bash -c` / `sh -c` wrapper in argv, the var will NOT expand and the
    # command will fail in a confusing way (received header = "Bearer $VAR").
    injected_vars = {env_var for _, env_var in injections}
    has_shell_wrapper = any(
        args.cmd[i] in ("bash", "sh", "zsh") and i + 1 < len(args.cmd) and args.cmd[i + 1] == "-c"
        for i in range(len(args.cmd))
    )
    if not has_shell_wrapper:
        argv_joined = " ".join(args.cmd)
        for var in injected_vars:
            if f"${var}" in argv_joined or f"${{{var}}}" in argv_joined:
                _emit_err(
                    f"command references ${var} in argv but no shell wrapper present. "
                    f"argv is exec'd directly — $VAR will NOT expand. "
                    f"Wrap in bash -c '...': "
                    f"`claude-secrets run --inject {var}=... -- bash -c 'your-command-with-${var}'`",
                    exit_code=3,
                )
                return

    try:
        result = runner.run_with_secret(
            injections, args.cmd, timeout_sec=args.timeout
        )
    except KeyError as e:
        audit.log("run_missing_secret", str(e.args[0]))
        _emit_err(str(e.args[0]), exit_code=2)
        return

    audit.log(
        "run",
        ",".join(n for n, _ in injections),
        exit_code=result.returncode,
        context=" ".join(args.cmd),
    )

    # Stream stdout/stderr to the appropriate channels.
    # Claude reads our JSON envelope; humans piping us might want the raw
    # streams. For now: emit JSON envelope only (Claude-friendly).
    _emit({
        "status": "ok",
        "exit_code": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    })


def cmd_status(args):
    """Report config + keychain reachability."""
    info = {
        "status": "ok",
        "config_dir": str(store.CONFIG_DIR),
        "manifest_exists": store.MANIFEST_PATH.exists(),
        "secret_count": len(store.list_secrets()),
    }
    # Probe keychain access without exposing any value.
    try:
        # Try a write+read+delete of a known-throwaway value.
        store.keyring.set_password("claude-secrets-probe", "self", "ok")
        v = store.keyring.get_password("claude-secrets-probe", "self")
        store.keyring.delete_password("claude-secrets-probe", "self")
        info["keychain_reachable"] = v == "ok"
    except Exception as e:
        info["keychain_reachable"] = False
        info["keychain_error"] = str(e)
    _emit(info)


def cmd_store_from(args):
    """Store a secret from a producer command's stdout — value never enters Claude's context.

    Runs CMD (optionally with other secrets injected via --inject, e.g. a DB URL),
    captures its stdout, and writes the stripped value straight to Keychain. The value
    lives only in the subprocess stdout -> this process's local -> keychain; we emit only
    a byte count, never the value. Use to store a credential Claude can *fetch* but must
    not *see* (e.g. a key decrypted out of a database).
    """
    injections: list[tuple[str, str]] = []
    for inj in args.inject:
        if "=" not in inj:
            _emit_err(f"--inject expects NAME=ENV_VAR, got: {inj}")
            return
        name, env_var = inj.split("=", 1)
        injections.append((name.strip(), env_var.strip()))

    cmd = getattr(args, "cmd", None) or []
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        _emit_err("no producer command provided after --")
        return

    try:
        result = runner.run_with_secret(injections, cmd, timeout_sec=args.timeout)
    except KeyError as e:
        audit.log("store_from_missing_secret", str(e.args[0]))
        _emit_err(str(e.args[0]), exit_code=2)
        return

    if result.returncode != 0:
        audit.log("store_from_producer_failed", args.name, exit_code=result.returncode)
        _emit_err(
            f"producer exited {result.returncode}; nothing stored. "
            f"stderr(sanitized): {result.stderr.strip()[:300]}",
            exit_code=result.returncode or 1,
        )
        return

    # The raw stdout, not the sanitized one. The sanitizer replaces anything
    # shaped like a key with a [REDACTED:...] label, and the value to store
    # IS a key: on 30 Nov 2026 a new sk-ant- key was stored as the 17
    # characters "[REDACTED:openai]" and lost.
    value = result.raw_stdout.strip()
    if not value:
        _emit_err("producer produced no stdout; nothing stored")
        return

    try:
        store.set_secret(args.name, value, description=args.description or "")
        audit.log("store_from", args.name)
        _emit({"status": "ok", "name": args.name, "action": "stored",
                "source": "command", "bytes": len(value)})
    except Exception as e:
        audit.log("store_from_store_failed", args.name, context=str(e))
        _emit_err(f"failed to store: {e}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="claude-secrets",
        description="Safe secret storage for Claude Code via macOS Keychain.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    # prompt
    p_prompt = sub.add_parser("prompt", help="Pop dialog and store a value.")
    p_prompt.add_argument("name", help="Secret name (e.g., STRIPE_KEY)")
    p_prompt.add_argument("--description", help="Optional metadata")
    p_prompt.add_argument(
        "--timeout", type=int, default=120, help="Dialog timeout in seconds"
    )
    p_prompt.set_defaults(func=cmd_prompt)

    # list
    p_list = sub.add_parser("list", help="List stored names + metadata. Give a word to search.")
    p_list.add_argument("search", nargs="*", help="Only names or descriptions that hold this word")
    p_list.set_defaults(func=cmd_list)

    # get: does not exist on purpose. The parser knows the word so that the
    # error says what to do, where argparse would only say "invalid choice".
    for word in ("get", "read", "show"):
        p_get = sub.add_parser(word, help=argparse.SUPPRESS)
        p_get.add_argument("name", nargs="?")
        p_get.set_defaults(func=cmd_get)

    # rm
    p_rm = sub.add_parser("rm", help="Delete a secret.")
    p_rm.add_argument("name")
    p_rm.set_defaults(func=cmd_rm)

    # rotate
    p_rot = sub.add_parser("rotate", help="Replace a secret's value.")
    p_rot.add_argument("name")
    p_rot.add_argument("--description")
    p_rot.add_argument("--timeout", type=int, default=120)
    p_rot.add_argument("--force", action="store_true")
    p_rot.set_defaults(func=cmd_rotate)

    # run
    p_run = sub.add_parser("run", help="Exec command with secrets injected.")
    p_run.add_argument(
        "--inject",
        action="append",
        default=[],
        metavar="NAME=ENV_VAR",
        help="Inject secret NAME as env var ENV_VAR. May be repeated.",
    )
    p_run.add_argument(
        "--timeout", type=int, default=600, help="Command timeout in seconds"
    )
    p_run.add_argument("cmd", nargs=argparse.REMAINDER, help="-- COMMAND ...")
    p_run.set_defaults(func=cmd_run)

    # status
    p_status = sub.add_parser("status", help="Report broker state.")
    p_status.set_defaults(func=cmd_status)

    # store-from
    p_sf = sub.add_parser(
        "store-from",
        help="Store a secret from a producer command's stdout (value never shown).",
    )
    p_sf.add_argument("name", help="Secret name to store under")
    p_sf.add_argument("--description", help="Optional metadata")
    p_sf.add_argument(
        "--inject", action="append", default=[], metavar="NAME=ENV_VAR",
        help="Inject an existing secret into the producer's env. May be repeated.",
    )
    p_sf.add_argument("--timeout", type=int, default=600, help="Producer timeout in seconds")
    # No `cmd` positional: the producer after "--" is supplied by main()'s pre-split,
    # so a REMAINDER here would greedily swallow --description/--inject.
    p_sf.set_defaults(func=cmd_store_from)

    return p


def main():
    # Split off the "-- PRODUCER-COMMAND" before argparse. argparse's REMAINDER
    # is unreliable when optionals (--description/--inject) precede a positional
    # like store-from's `name` — it swallows the optionals into the command.
    # Splitting on the first standalone "--" ourselves is the robust convention
    # and is backward compatible (only activates when "--" is present).
    raw = sys.argv[1:]
    producer = None
    if "--" in raw:
        i = raw.index("--")
        raw, producer = raw[:i], raw[i + 1:]

    # Output is always JSON. The skill has always written `--json` after each
    # command, and argparse refused it ("unrecognized arguments: --json"), so
    # an agent that followed the skill got an error. Accept it and ignore it.
    raw = [a for a in raw if a != "--json"]

    parser = build_parser()
    args = parser.parse_args(raw)
    if producer is not None:
        args.cmd = producer

    # Legacy safety: if a subcommand still captured a leading "--", drop it.
    if hasattr(args, "cmd") and args.cmd and args.cmd[0] == "--":
        args.cmd = args.cmd[1:]

    try:
        args.func(args)
    except Exception as e:
        # Last-resort safety net; never let raw values escape via exception.
        _emit_err(f"unexpected error: {type(e).__name__}")


if __name__ == "__main__":
    main()
