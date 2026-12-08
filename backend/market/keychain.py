"""Reads the Groww secrets from the macOS Keychain. Values never appear in errors or logs."""
import subprocess

from pydantic import SecretStr

SERVICE = "trader-app.groww"
ACCOUNTS = ("totp_token", "totp_secret")


class SecretMissing(Exception):
    """A Keychain secret is absent or empty. The message names the account, never a value."""


def read_secret(account: str, run=subprocess.run) -> SecretStr:
    try:
        result = run(
            ["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", account, "-w"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SecretMissing(
            f"Keychain secret '{account}' could not be read ({type(exc).__name__}); see runbook section Groww"
        ) from None
    value = (result.stdout or "").strip()
    if result.returncode != 0 or not value:
        raise SecretMissing(f"Keychain secret '{account}' is missing or empty; see runbook section Groww")
    return SecretStr(value)
