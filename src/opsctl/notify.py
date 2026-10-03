"""Deliver durable outbox events to operator-registered recipients through the existing Hermes sender."""

import os
import subprocess

from opsctl.evidence import redact
from opsctl.models import NotificationRecipient

# Variables the sender needs to locate its own profile on each platform; nothing else is inherited.
PASSTHROUGH = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
               "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOME", "LANG", "LC_ALL", "TMPDIR")


def message(event: dict) -> tuple[str, str]:
    subject = f"[Software Factory] {event['kind']} {event['project_id']}"
    summary = redact(str(event["payload"].get("summary", "")))[:500]
    body = "\n".join([
        f"event_id: {event['event_id']}", f"job_id: {event['job_id']}", f"status: {event['kind']}",
        *([f"summary: {summary}"] if summary else []),
        f"Review with factory_status (cursor {event['event_id'] - 1}). Duplicate event_id values are the same event.",
    ])
    return subject, body


def send(recipient: NotificationRecipient, event: dict) -> tuple[str | None, bool]:
    """Return (error_code, permanent). A lost response may cause a duplicate; the event ID identifies it."""
    subject, body = message(event)
    environment = {key: os.environ[key] for key in PASSTHROUGH if key in os.environ}
    if recipient.hermes_home:
        environment["HERMES_HOME"] = str(recipient.hermes_home)
    if recipient.hermes_runtime_dir:
        environment["HERMES_RUNTIME_DIR"] = str(recipient.hermes_runtime_dir)
    argv = [str(recipient.executable), "send", "--to", recipient.target, "--subject", subject, "--file", "-", "--quiet"]
    try:
        completed = subprocess.run(argv, input=body.encode("utf-8"), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=environment, timeout=recipient.timeout_seconds)
    except subprocess.TimeoutExpired:
        return "NOTIFY_TIMEOUT", False
    except OSError:
        return "NOTIFY_UNAVAILABLE", False
    if completed.returncode == 0:
        return None, False
    if completed.returncode == 2:
        return "NOTIFY_CONFIG_INVALID", True  # Usage errors do not improve with retries.
    return "NOTIFY_FAILED", False
