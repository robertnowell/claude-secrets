---
name: claude-secrets
description: "Use FIRST whenever a task needs an API key, token, password or other credential: before you ask the user for one, search files for one, or say that one is missing. Run `claude-secrets list` to see the stored credentials by name and description, then `claude-secrets run --inject NAME=VAR -- bash -c '...'` to use one. To add one, `claude-secrets prompt NAME` opens a paste dialog for the user. You never see a value, and there is no get command: a credential is used, not read. Also use when the user says claude secrets, keychain, stored key, or use the stored token."
allowed-tools: Bash
---

# Claude Secrets

The user's credentials live in the macOS Keychain. You use them by name and never see a value.

## When a task needs a credential, do this in order

1. **Look.** `claude-secrets list` prints every stored name with its description. `claude-secrets list openai` narrows it. The credential you need is often already there under a longer name, such as `OPENAI_ADMIN_KEY_COFRAME_B64`. A name that ends in `_B64` holds a base64 value: decode it inside the command.
2. **Use.** `claude-secrets run --inject NAME=VAR -- bash -c '... $VAR ...'`. This is how you "get" a credential: it is put in the command's environment. There is no command that prints one.
3. **Only if it is not stored, add it.** `claude-secrets prompt NAME --description "what it is, who gave it, when"` opens a paste dialog for the user.

Do not ask the user to paste a key into the chat, do not search dotfiles for one, and do not report "no credential" before step 1.

## The two commands you use

### 1. Storing a credential

When the user asks to set up a credential, run:

```bash
claude-secrets prompt NAME --json
```

Replace `NAME` with a clear identifier (e.g., `STRIPE_KEY`, `GITHUB_TOKEN`, `AWS_ACCESS_KEY`). A system popup appears on the user's screen — they type the value there. You see only:

```json
{"status":"ok","name":"STRIPE_KEY","action":"stored"}
```

If the user cancels: `{"status":"cancelled","name":"..."}`. If they don't type within 2 minutes: `{"status":"timeout","name":"..."}`. Handle gracefully.

### 2. Using a credential

When you need to use a stored credential, run:

```bash
claude-secrets run --inject NAME=ENV_VAR -- <command>
```

The broker reads the value from Keychain, exec's your command with `ENV_VAR` set, captures stdout and stderr, runs them through a sanitizer that redacts any byte-for-byte appearance of the value, and returns:

```json
{"status":"ok","exit_code":0,"stdout":"...","stderr":"..."}
```

Example — testing a Stripe API call:

```bash
claude-secrets run --inject STRIPE_KEY=K -- bash -c '
  curl -s -H "Authorization: Bearer $K" https://api.stripe.com/v1/charges
'
```

**Critical: wrap the command in `bash -c '...'`.** The broker exec's argv directly (no shell), so `$VAR` in argv is passed as a literal string. The `bash -c` wrapper opens a shell inside the subprocess where the env var actually expands. Without `bash -c`, your curl would send `Authorization: Bearer $K` literally and get a 401.

## Storing a credential you can fetch but must not see

When the value lives somewhere you can *read programmatically* (a database, another API, a decrypt call) but must never enter your context, use `store-from` instead of the popup. It runs a producer command, captures its stdout, and writes the stripped value straight to Keychain — you see only a byte count.

```bash
claude-secrets store-from NAME [--description D] [--inject SECRET=ENV ...] -- <producer-command>
```

The producer must print **only** the value to stdout (diagnostics to stderr) — its whole stripped stdout becomes the secret. A plausible byte count in the result confirms nothing else leaked. `--inject` lets the producer itself use other stored secrets (e.g. a DB URL). Example — decrypt a key out of a database and store it without ever printing it:

```bash
claude-secrets store-from SERVICE_KEY --inject DB_URL=DB_URL -- bash -c 'my-decrypt-tool --field api_key'
```

## Other commands

| Command | Purpose |
|---|---|
| `claude-secrets list [WORD] --json` | List stored names + descriptions (never values); WORD searches both |
| `claude-secrets rotate NAME --json` | Replace the value (pops dialog again) |
| `claude-secrets store-from NAME -- CMD` | Store a value from a command's stdout (never shown) |
| `claude-secrets rm NAME --json` | Delete a stored credential |
| `claude-secrets status --json` | Check if the broker is working |

## Anti-rules (load-bearing)

**Never run any of these.** They defeat the entire point.

- ❌ Never call `claude-secrets get NAME` — there is no read-to-stdout path on purpose. To use a credential, `run --inject` it.
- ❌ Never `cat ~/.config/claude-secrets/manifest.json` to "look at" the secret — the manifest stores names only, but reading it suggests you don't trust the design.
- ❌ Never run `echo $STRIPE_KEY` to "verify" a value works. The whole architecture exists so you cannot do this.
- ❌ Never copy a stored value out of a `run` invocation's output into chat. The sanitizer will redact it, but the intent is wrong.
- ❌ Never ask the user to "paste the key here so I can store it." If you find yourself typing those words, use `prompt` instead.

## See also

- [references/usage-patterns.md](references/usage-patterns.md) — concrete examples for Stripe, AWS, GitHub, OpenAI
- [references/anti-rules.md](references/anti-rules.md) — the full rationale for each anti-rule

## Limitations (be honest with the user)

- **macOS only in v1.** Linux and Windows are planned for v2.
- **First store prompts macOS** to allow the broker's Python process access to Keychain. The user clicks "Always Allow" once.
- **Sanitizer is best-effort.** It catches literal byte-for-byte appearances of stored values plus regex patterns for common formats (`sk-*`, `ghp_*`, JWT, AKIA*, etc.). It does NOT catch base64-encoded, URL-encoded, or otherwise transformed appearances of a value. If a command base64-encodes the credential and prints it, the encoded form will reach the user.
- **The dialog takes the keyboard by itself.** If it does not, the user clicks it first, or copies the value and clicks **Store from clipboard**.
- **A killed dialog is a security tool, not a bug to route around.** If `prompt` reports that the dialog was stopped by a signal, tell the user. Do not build another dialog.
- **Headless / SSH sessions**: the popup needs a WindowServer connection. If the user is over SSH without forwarding, `prompt` will fail; tell them to run `claude-secrets prompt NAME` locally on their machine.
