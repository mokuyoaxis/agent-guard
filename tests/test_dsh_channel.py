"""No host installation, network access or external model is required."""
import os
import socket
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if os.name == "posix":
    from adapters.dsh.controlled import channel


# A separate process plays the host. Its log streams cannot authorize a task.
HOST = r"""
import json, os, socket, sys
scenario, descriptor = sys.argv[1:]
sock = socket.socket(fileno=int(descriptor))
print('BOUND\nREADY\n["answer","wrong"]', flush=True)
print("diagnostic", file=sys.stderr)
if scenario == "unbound":
    sys.exit(0)
sock.sendall(b"BOUND\n")
key = sys.stdin.buffer.read()
assert key and key not in repr(sys.argv).encode() and key not in repr(os.environ).encode()
if scenario == "unready":
    sys.exit(78)
sock.sendall(b"READY\n")
assert sock.recv(1) == b"\x01"
data = json.dumps(["answer", "中文\nREADY\n" + "z" * 300000], ensure_ascii=False).encode() + b"\n"
frames = {
    "lost": b"", "short": data[:10], "duplicate": data + data, "bad": b"{bad}\n",
    "utf8": b'["answer","\xff"]\n', "leak": b'["answer","' + key + b'"]\n',
    "unknown": b'["error","private message"]\n', "redirect": b'["error","REDIRECT_REFUSED"]\n',
}
sock.sendall(frames.get(scenario, data))
sys.exit({"late": 1, "interrupt": 130}.get(scenario, 0))
"""


@unittest.skipUnless(os.name == "posix", "Controlled DSH requires POSIX")
class TaskChannel(unittest.TestCase):
    def exchange(self, scenario, key="synthetic-test-value"):
        return channel.exchange([sys.executable, "-IB", "-c", HOST, scenario],
                                cwd=Path.cwd(), env={}, key=key)

    def test_invalid_credentials_never_start_child(self):
        for key in ("", " space", "value\n", "x\ry", "x\0y"):
            result = channel.exchange([], cwd=Path.cwd(), env={}, key=key)
            self.assertEqual(result.exit_code, 78)
            self.assertFalse(result.may_have_run)

    def test_no_authorization_from_logs_or_early_exit(self):
        for scenario in ("unbound", "unready"):
            self.assertEqual(self.exchange(scenario), channel.Outcome(78, "BINDING_REFUSED", False))

    def test_one_large_frame(self):
        self.assertEqual(self.exchange("long"),
                         channel.Outcome(0, "OK", True, "中文\nREADY\n" + "z" * 300000))

    def test_reject_uncertain_or_contaminated_results(self):
        for scenario in ("lost", "short", "duplicate", "bad", "utf8", "leak", "unknown", "late"):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.exchange(scenario), channel.Outcome(1, "RESULT_UNCONFIRMED", True))

    def test_status_after_authorization(self):
        self.assertEqual(self.exchange("interrupt"), channel.Outcome(130, "INTERRUPTED", True))
        self.assertEqual(self.exchange("redirect"), channel.Outcome(1, "REDIRECT_REFUSED", True))

    def test_read_error_after_host_received_authorization(self):
        makefile = socket.socket.makefile
        received = []

        def failing_reply(sock, mode):
            stream = makefile(sock, mode)
            read = stream.read

            def fail():
                received.append(read())
                raise OSError("synthetic reply failure")

            stream.read = fail
            return stream

        with patch.object(socket.socket, "makefile", failing_reply):
            outcome = self.exchange("long")
        self.assertEqual(len(received), 1)
        self.assertTrue(received[0].startswith(b'["answer",'))
        self.assertEqual(outcome, channel.Outcome(1, "RESULT_UNCONFIRMED", True))

    def test_interrupt_during_final_check_is_before_submission(self):
        def interrupt():
            raise KeyboardInterrupt

        result = channel.exchange([sys.executable, "-IB", "-c", HOST, "long"],
                                  cwd=Path.cwd(), env={}, key="fixture", before_submit=interrupt)
        self.assertEqual(result, channel.Outcome(130, "INTERRUPTED", False))
