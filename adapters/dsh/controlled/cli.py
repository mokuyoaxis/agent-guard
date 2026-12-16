#!/usr/bin/env -S python3 -IB
"""Run one controlled DSH task with foreground Bash result protection."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from controlled import channel
    from controlled.bootstrap import host_environment, prepare
    from controlled.config import Store, route
    from controlled.installation import HERE, ROOT, Refused, verify
else:
    from . import channel
    from .bootstrap import host_environment, prepare
    from .config import Store, route
    from .installation import HERE, ROOT, Refused, verify


KEY = "AGENT_GUARD_DSH_API_KEY"
USAGE = """Usage: agent-guard-dsh init --host-executable PATH --base-url URL --model ID [--replace]
       agent-guard-dsh check [--json]
       agent-guard-dsh run -- TASK
       agent-guard-dsh --help | --version

Ubuntu 24.04 x86_64, Node 24.22.3, pinned DSH 0.3.0-alpha.1.
init   Verify an absolute DSH executable and bind a private account profile.
       Use HTTPS /v1 or HTTP /v1 on 127.0.0.1 or [::1]. Review changes before --replace.
check  Inspect the installation and profile offline. Does not start DSH.
run    Start one headless task here. Pass one quoted argument after --.
       Set AGENT_GUARD_DSH_API_KEY in the environment. Keep secrets out of TASK.
       Only direct foreground Bash results are covered. Host logs may retain raw output.

After MAY_HAVE_RUN, check the workspace and session before retrying."""


def parse(args):
    if not args:
        raise Refused("USAGE")
    command, *tail = args
    if command in ("--help", "--version") and not tail:
        return command, {}
    if command == "check" and tail in ([], ["--json"]):
        return command, {"json": bool(tail)}
    if command == "run" and len(tail) == 2 and tail[0] == "--" and tail[1].strip() and tail[1] != "-":
        return command, {"task": tail[1]}
    if command != "init":
        raise Refused("USAGE")
    required = {"--host-executable", "--base-url", "--model"}
    options = {}
    while tail:
        flag = tail.pop(0)
        if flag in options:
            raise Refused("USAGE")
        if flag == "--replace":
            options[flag] = True
        elif flag in required and tail and not tail[0].startswith("--"):
            options[flag] = tail.pop(0)
        else:
            raise Refused("USAGE")
    if not required.issubset(options):
        raise Refused("USAGE")
    executable = Path(options["--host-executable"])
    if not executable.is_absolute():
        raise Refused("HOST_UNSUPPORTED")
    return command, dict(executable=executable, model=options["--model"],
                         url=route(options["--base-url"], options["--model"]),
                         replace="--replace" in options)


def run(generation, task):
    host = generation.installation
    record = (generation.state / "record.json").read_bytes()

    def recheck():
        # A concurrent replacement can select another generation for future tasks.
        if verify(host.executable) != host or generation.record() != record:
            raise Refused("INSTALL_DRIFT")

    command = [host.node, "--no-global-search-paths", HERE / "run.mjs",
               host.executable, generation.url, task]
    key = os.environ.get(KEY, "")
    if not key:
        raise Refused("CREDENTIAL_MISSING")
    if not key.isascii() or not key.isprintable() or key.strip() != key:
        raise Refused("CREDENTIAL_INVALID")
    directory = Path(tempfile.mkdtemp(dir=generation.state, prefix="session-"))
    outcome = channel.exchange(command, cwd=Path.cwd(), env=host_environment(generation, directory),
                               key=key, before_submit=recheck)
    return outcome


def main(args):
    try:
        command, options = parse(args)
    except Refused as error:
        print(str(error), file=sys.stderr)
        return 2 if str(error) == "USAGE" else 78
    if command == "--help":
        print(USAGE)
        return 0
    if command == "--version":
        print(json.loads((ROOT / "package.json").read_bytes())["version"])
        return 0
    version = None
    try:
        store = Store.current()
        if command == "init":
            store.initialize(**options, prepare=prepare)
            print("Host initialized.")
            return 0
        if command == "run":
            outcome = run(store.check(), **options)
        else:
            version = store.check().installation.version
        code = "OK"
    except KeyboardInterrupt:
        print("INTERRUPTED NOT_SUBMITTED" if command == "run" else "INTERRUPTED", file=sys.stderr)
        return 130
    except Refused as error:
        code = str(error)
        version = error.version
    except (OSError, KeyError, RuntimeError):
        code = "PROFILE_INVALID"
    if command == "run":
        if code == "OK":
            if outcome.exit_code == 0:
                sys.stdout.write(outcome.answer)
            else:
                state = "MAY_HAVE_RUN" if outcome.may_have_run else "NOT_SUBMITTED"
                print(outcome.code, state, file=sys.stderr)
            return outcome.exit_code
        print(code, "NOT_SUBMITTED", file=sys.stderr)
    elif command == "init":
        print(code, file=sys.stderr)
    elif options["json"]:
        print(json.dumps(dict(schema=1, scope="static", ok=code == "OK", code=code,
                              hostVersion=version, credentialPresent=bool(os.environ.get(KEY)),
                              binding="NOT_RUN")))
    else:
        print(f"Static check: {code}. Binding not run.")
    return 0 if code == "OK" else 78


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
