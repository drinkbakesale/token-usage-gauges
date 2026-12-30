"""Status-line wrapper: keep the seven-day and five-hour readings, then run the previous command.

    statusline_wrapper.py SPOOL LC_CTYPE_MARK ORIGINAL_COMMAND

Standalone (standard library only) so the installed copy needs nothing else.
It stores only the two percentages, their reset times, the capture time and
hashed session ids, writes nothing to stdout, and then replaces itself with
``/bin/sh -c ORIGINAL_COMMAND`` on the same input.
"""

import hashlib
import json
import math
import os
import signal
import sys
import tempfile
import time

MAX_PAYLOAD = 1024 * 1024
MAX_SESSIONS = 64


def _number(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def _five_hour(payload, old, now):
    """The five-hour reading to keep: this one, or the one already held."""
    try:
        window = payload["rate_limits"]["five_hour"]
        used, resets = window["used_percentage"], window["resets_at"]
    except (KeyError, TypeError):
        return old
    if not (_number(used) and 0 <= used <= 100 and _number(resets) and resets > now):
        return old
    # Use only rises inside a window, so a lower figure is an idle session repeating itself.
    if (isinstance(old, dict) and old.get("resets_at") == resets
            and _number(old.get("used_percent")) and old["used_percent"] > used):
        used = old["used_percent"]
    return {"observed_at": now, "used_percent": used, "resets_at": resets}


def capture(data, spool, now=None):
    """Write the reading in ``data`` to ``spool``; do nothing if there is none."""
    if len(data) > MAX_PAYLOAD:
        return
    now = time.time() if now is None else now
    payload = json.loads(data)
    window = payload["rate_limits"]["seven_day"]
    used, resets = window["used_percentage"], window["resets_at"]
    if not (_number(used) and 0 <= used <= 100 and _number(resets) and resets > now):
        return

    try:
        with open(spool, "rb") as stream:
            old = json.loads(stream.read(MAX_PAYLOAD))
        sessions = dict(old["sessions"])
    except (OSError, ValueError, KeyError, TypeError):
        old, sessions = {}, {}
    session = payload.get("session_id")
    key = hashlib.sha256(str(session).encode()).hexdigest()[:16] if session else None
    # An idle session redraws the figures it last received. If it repeats itself
    # and another session has since seen more use, that is not a new reading.
    if (key and sessions.get(key) == [used, resets] and old.get("resets_at") == resets
            and _number(old.get("used_percent")) and used < old["used_percent"]):
        return
    if key:
        sessions.pop(key, None)
        sessions[key] = [used, resets]
    sessions = dict(list(sessions.items())[-MAX_SESSIONS:])

    record = {"observed_at": now, "used_percent": used, "resets_at": resets, "sessions": sessions}
    five = _five_hour(payload, old.get("five_hour"), now)
    if five:
        record["five_hour"] = five

    handle, temp = tempfile.mkstemp(dir=os.path.dirname(spool), suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(record, stream)
        os.replace(temp, spool)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def delegate(command, data):
    """Become the previous status-line command, fed exactly ``data``."""
    if not command:
        return 0
    # Python ignores these; the command must get the defaults back.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    try:
        stream = tempfile.TemporaryFile()
        stream.write(data)
        stream.seek(0)
        os.dup2(stream.fileno(), 0)
    except OSError:  # no temporary space: feed it through a pipe instead
        import subprocess
        code = subprocess.run(["/bin/sh", "-c", command], input=data).returncode
        return code if code >= 0 else 128 - code
    os.execv("/bin/sh", ["/bin/sh", "-c", command])


def main(argv):
    spool, locale_mark, command = argv
    # Python may set LC_CTYPE at start-up; hand on what the caller actually had.
    if locale_mark:
        os.environ["LC_CTYPE"] = locale_mark[1:]
    else:
        os.environ.pop("LC_CTYPE", None)
    data = sys.stdin.buffer.read()
    try:
        capture(data, spool)
    except Exception:  # capture must never stop the status line
        pass
    return delegate(command, data)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
