import base64
import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOOD = str(ROOT / "blood/build/mailctl")
INSTALLED = Path(os.environ.get("MAILCTL_ORIGINAL", str(Path.home() / "bin/mailctl")))
HANG_UP = object()

COMMANDS = [
    "inbox --json",
    "--json inbox",
    "inbox",
    "inbox --json --limit 5 --no-color",
    "search --from a@b.c --json",
    "search --json -- -h",
    "show 12 --json",
    "show --json",
    "inbox --json --help",
    "inbox --json -h",
    "--json",
    "--json --version",
    "--version",
    "version --json",
    "attachments 4 --json",
    "index status --json",
    "delete 4 --json",
    "send --json",
    "trash 4 --json",
    "nonsense --json",
    "--account a inbox --json",
    "stats --json extra",
    "help inbox",
    "help --json",
    "splash --json",
    "completion bash",
    "template list --json"
]
LIVE = [
    "accounts --json",
    "stats --json",
    "inbox --json",
    "inbox --json --limit 3",
    "mailboxes --json",
    "categories --json",
    "unread --json --limit 5",
    "flags --json",
    "rules --json",
    "search --json --subject the --limit 5",
    "show 999999999 --json",
    "inbox --json --bogus",
    "schema --json",
    "vips --json",
    "inbox"
]


def ran(stdout="", stderr="", code=0, **extra):
    encode = lambda text: base64.b64encode(text.encode()).decode()
    return {"status": "completed", "protocolVersion": 1, "exitCode": code, "stdoutBase64": encode(stdout), "stderrBase64": encode(stderr), **extra}


ANSWERS = {
    "ok": ran('{"items": []}\n'),
    "unicode": ran("café 📷\n", "note – partial\n"),
    "exit 1": ran('{"status": "error"}\n', "no\n", 1),
    "exit 2": ran("", '{"code": "usage"}\n', 2),
    "large": ran("0123456789abcdef" * 300_000),
    "empty": ran(),
    "slashes": ran(json.dumps({"text": "???" * 9000}, indent=2) + "\n"),
    "failed": {"status": "error", "protocolVersion": 1, "code": "full_disk_access_required", "message": "no"},
    "busy": {"status": "error", "protocolVersion": 1, "code": "capability_host_busy", "message": "busy"},
    "protocol": ran("x", protocolVersion=99),
    "bad base64": ran(stdoutBase64="a"),
    "no output": {"status": "completed", "protocolVersion": 1, "exitCode": 0},
    "hang up": HANG_UP,
    "not json": bytes([0, 0, 0, 3]) + b"abc",
    "zero frame": bytes(4),
    "short frame": bytes([0, 0, 0, 9]) + b"abc",
}


def read(connection, size):
    data = b""
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


@contextlib.contextmanager
def fake_host(reply, mode=0o600):
    root = tempfile.mkdtemp(prefix="bp", dir="/tmp")
    path = f"{root}/host.sock"
    asked = []
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    os.chmod(path, mode)
    server.listen(8)

    def serve():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            with connection, contextlib.suppress(OSError, EOFError):
                asked.append(json.loads(read(connection, struct.unpack("!I", read(connection, 4))[0])))
                if reply is not HANG_UP:
                    body = reply if isinstance(reply, bytes) else json.dumps(reply).replace("/", "\\/").encode()
                    connection.sendall(body if isinstance(reply, bytes) else struct.pack("!I", len(body)) + body)

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield path, asked
    finally:
        server.close()
        shutil.rmtree(root, ignore_errors=True)


def run(program, line, env):
    done = subprocess.run([program, *line.split()], capture_output=True, env={**os.environ, **env}, timeout=120)
    return done.returncode, done.stdout, done.stderr


def steady(result):
    code, out, err = result
    return code, [line for line in out.splitlines() if b'"secondsSince' not in line], err


def faked(program, original, line, reply, mode=0o600):
    with fake_host(reply, mode) as (path, asked):
        code, out, err = run(program, line, {"MAILCTL_CAPABILITY_HOST_SOCKET": path, "MAILCTL_ORIGINAL": original})
        sent = [{key: value for key, value in request.items() if key != "deadlineEpoch"} for request in asked]
        return code, out.replace(path.encode(), b"@"), err.replace(path.encode(), b"@"), sent[-1:]


def main():
    with tempfile.TemporaryDirectory() as folder:
        original = Path(folder) / "mailctl"
        original.write_text("".join(line for line in INSTALLED.read_text().splitlines(True) if not line.startswith("export ")))
        original.chmod(0o700)
        cases = [(line, "ok", 0o600) for line in COMMANDS]
        cases += [(line, name, 0o600) for name in ANSWERS for line in ["accounts --json","stats --json"]]
        cases += [(LIVE[0], "ok", 0o666)]
        target = str(original)
        failed = []
        for line, name, mode in cases:
            want = faked(target, target, line, ANSWERS[name], mode)
            got = faked(BLOOD, target, line, ANSWERS[name], mode)
            if want != got:
                failed.append({"line": line, "answer": name, "want": repr(want)[:500], "got": repr(got)[:500]})
        for name in ("ok", "empty", "slashes"):
            want = faked(target, target, LIVE[0], ANSWERS[name])
            if want != faked(BLOOD, "/usr/bin/false", LIVE[0], ANSWERS[name]):
                failed.append({"line": LIVE[0], "answer": name, "handed over": True})
        report = {"cases": len(cases), "same": len(cases) - len(failed), "failed": failed}
        if "--live" in sys.argv:
            want = {line: steady(run(str(INSTALLED), line, {})) for line in LIVE}
            differ = [line for line in LIVE if want[line] != steady(run(BLOOD, line, {"MAILCTL_ORIGINAL": str(INSTALLED)}))]
            alone = [line for line in LIVE if want[line] == steady(run(BLOOD, line, {"MAILCTL_ORIGINAL": "/usr/bin/false"}))]
            report["live"] = {"cases": len(LIVE), "same": len(LIVE) - len(differ), "differ": differ, "handed over": [line for line in LIVE if line not in alone]}
            failed += differ
        print(json.dumps(report, indent=2))
        return 1 if failed else 0


raise SystemExit(main())
