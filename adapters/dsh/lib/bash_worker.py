"""One framed pair per process, no raw diagnostics."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "skills/exfil-guard/scripts"))
from sanitize import sanitize_text, Unscannable

LIMIT = 1024 * 1024


def protect():
    data = sys.stdin.buffer.read(LIMIT + 1)
    if len(data) > LIMIT:
        return "SIZE"
    request = json.loads(data.decode("utf-8"))
    if not isinstance(request, dict) or set(request) != {"workspace", "stdout", "stderr"}:
        return "INPUT"
    if not all(isinstance(x, str) for x in request.values()):
        return "INPUT"
    root = request["workspace"]
    if not Path(root).is_absolute() or "\0" in root:
        return "INPUT"
    root.encode()
    pair = []
    for stream in ("stdout", "stderr"):
        text = request[stream]
        text.encode()
        result = sanitize_text(text, "llm-request", workspace=root)
        if result["exempted"]:
            return "EXEMPT"
        if result["decision"] == "ALLOW":
            pair.append(None)
        elif result["decision"] == "SANITIZE":
            pair.append([len(result["plan"]), result["text"]])
        else:
            return "POLICY"
    return pair


try:
    response = protect()
except (ValueError, OSError, Unscannable):
    response = "SCAN"
payload = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode()
sys.stdout.buffer.write(payload if len(payload) <= 2 * LIMIT else b'"SIZE"')
