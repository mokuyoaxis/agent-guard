"""Installed CLI on a fresh CI account. Only loopback and synthetic data."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pwd
import secrets
import subprocess
import sys
import threading
import time


def main(root):
    if not __debug__:
        raise RuntimeError("Assertions are required")
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    config = home / ".config/agent-guard/dsh"
    states = home / ".local/state/agent-guard/dsh"
    if config.exists() or states.exists():
        raise RuntimeError("Use a disposable account without a controlled profile")

    guard = root / "guard/node_modules"
    cli = guard / ".bin/agent-guard-dsh"
    package = guard / "@mokuyoaxis/agent-guard"
    assert cli.is_symlink() and cli.resolve() == package / "adapters/dsh/controlled/cli.py"
    binary = root / "host/node_modules/.bin/dsh"
    work = root / "external project"
    work.mkdir()
    (work / "sitecustomize.py").write_text("raise SystemExit('unexpected project import')\n")
    token = "ghp_" + hashlib.sha256(secrets.token_bytes(32)).hexdigest()[:36]
    long_marker = secrets.token_hex(16)
    key = secrets.token_hex(24)
    task = "--help 运行一次测试"
    answer = "Synthetic test complete."
    script = ('echo 1 >> runs\n'
              'if [[ -v AGENT_GUARD_DSH_API_KEY ]]; then exit 42; fi\n'
              f'echo "{token}"\necho "diagnostic {token}" >&2\nexit 1\n')
    (work / "fixture.sh").write_text(script)
    (work / "clean.sh").write_text("echo clean >> runs\necho 'build passed'\n")
    (work / "failure.sh").write_text("echo fail >> runs\necho 'parser.c:17: missing bracket' >&2\nexit 2\n")
    (work / "long.sh").write_text(
        f"echo long >> runs\necho {long_marker}\nyes SAMPLEBODY | head -c 3000000\n"
        "echo 'short peer diagnostic' >&2\nexit 1\n")
    # Both refusal targets are directories. Neither command can remove them.
    (work / "fixture").mkdir()
    commands = ["bash clean.sh", "bash failure.sh", "bash fixture.sh", "bash long.sh",
                "rm -- .", "cd fixture && rm -- .nested"]
    (work / "fixture/.nested").mkdir()
    requests = []
    arrivals = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            arrivals.append(time.monotonic())
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization") == "Bearer " + key, body))
            step = len(requests) - 1
            delta = {"role": "assistant"}
            if step < len(commands):
                args = {"command": commands[step], "description": "Check synthetic diagnostics"}
                delta["tool_calls"] = [dict(index=0, id=f"check{step}", type="function",
                                            function=dict(name="bash", arguments=json.dumps(args)))]
            else:
                delta["content"] = answer

            def chunk(message, reason):
                choice = dict(index=0, delta=message, finish_reason=reason)
                event = dict(id="fixture", object="chat.completion.chunk", created=0,
                             model=body["model"], choices=[choice])
                return "data: " + json.dumps(event) + "\n\n"

            data = (chunk(delta, None) + chunk({}, "tool_calls" if "tool_calls" in delta else "stop")
                    + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def invoke(*args, status=0, authorized=False):
        env = dict(os.environ, PYTHONPATH=str(work))
        env.pop("AGENT_GUARD_DSH_API_KEY", None)
        if authorized:
            env["AGENT_GUARD_DSH_API_KEY"] = key
        result = subprocess.run([cli, *args], env=env, cwd=work, capture_output=True,
                                text=True, timeout=120)
        assert all(s not in result.stdout + result.stderr for s in (key, token, long_marker, str(root), "Traceback"))
        assert result.returncode == status, (args[0], result.returncode, result.stderr[:100])
        if not status:
            assert not result.stderr
        return result.stdout, result.stderr

    assert "run -- TASK" in invoke("--help")[0]
    assert invoke("--version")[0].strip() == json.loads((package / "package.json").read_bytes())["version"]
    assert json.loads(invoke("check", "--json", status=78)[0])["code"] == "NOT_INITIALIZED"
    assert not config.exists() and not states.exists()
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1"
            invoke("init", "--host-executable", str(binary), "--base-url", url, "--model", "test/model")
            check = json.loads(invoke("check", "--json")[0])
            assert check["ok"] and check["binding"] == "NOT_RUN" and not check["credentialPresent"]
            assert invoke("run", "--", task, status=78)[1] == "CREDENTIAL_MISSING NOT_SUBMITTED\n"
            assert not requests and not list(states.rglob("*.zstd")) and not (work / "runs").exists()
            assert invoke("run", "--", task, authorized=True) == (answer, "")
        finally:
            server.shutdown()

    assert len(requests) == 7
    assert all(path == "/v1/chat/completions" and auth for path, auth, _ in requests)
    withheld = (key, token, long_marker, "SAMPLEBODY", "short peer diagnostic")
    assert all(s not in str(requests) for s in withheld)
    assert any(m["role"] == "user" and m["content"] == [{"type": "text", "text": task}]
               for m in requests[0][2]["messages"])
    replies = [body["messages"][-1]["content"] for _, _, body in requests[1:]]
    clean, failure, reply, long_output, denied, asked = replies
    assert "build passed" in clean
    assert "parser.c:17: missing bracket" in failure and "[exit code: 2]" in failure
    assert reply.count("ghp_<REDACTED>") == 2 and "diagnostic" in reply and "[exit code: 1]" in reply
    assert "exit=1 disclosure=withheld reason=INCOMPLETE" in long_output
    assert (work / "runs").read_text().splitlines() == ["clean", "fail", "1", "long"]
    assert "[agent-guard] BLOCKED [BLOCK_PROTECTED_PATH]" in denied
    assert "[agent-guard] COMPOUND_CWD_DELETE:" in asked
    assert "approval unavailable in headless mode" in asked
    session, = states.rglob("*.zstd")
    js = 'process.stdout.write(require("zlib").zstdDecompressSync(require("fs").readFileSync(process.argv[1])))'
    data = subprocess.check_output(["node", "-e", js, session])
    assert all(s.encode() not in data for s in withheld)
    results = [e["data"]["message"] for e in map(json.loads, data.splitlines()) if e["type"] == "tool/result"]
    assert [result["content"][0]["text"] for result in results] == replies
    logs = list(states.rglob("*.log"))
    print(json.dumps({
        "requests": len(requests),
        "session_results": len(results),
        "matching_raw_logs": sum(long_marker.encode() in path.read_bytes() for path in logs),
        "interval_ms": dict(zip(
            ("clean", "failure", "redacted", "incomplete", "deny", "ask"),
            (round((b - a) * 1000) for a, b in zip(arrivals, arrivals[1:])),
        )),
    }))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
