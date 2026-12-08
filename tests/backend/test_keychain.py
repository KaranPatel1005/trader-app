import subprocess

import pytest

from backend.market.keychain import SecretMissing, read_secret


def test_read_secret_runs_security_with_service_and_account():
    calls = []

    def run(args, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 0, "s3cr3t\n", "")

    assert read_secret("totp_token", run=run).get_secret_value() == "s3cr3t"
    assert calls[0][0] == ["/usr/bin/security", "find-generic-password", "-s", "trader-app.groww",
                           "-a", "totp_token", "-w"]
    assert calls[0][1] == {"capture_output": True, "text": True, "timeout": 10}


@pytest.mark.parametrize("rc,out", [(44, ""), (0, "  \n")])
def test_missing_or_empty_secret_raises_without_value(rc, out):
    def run(args, **kw):
        return subprocess.CompletedProcess(args, rc, out, "security: SecKeychainSearch… s3cr3t")

    with pytest.raises(SecretMissing) as e:
        read_secret("totp_secret", run=run)
    assert "totp_secret" in str(e.value) and "s3cr3t" not in str(e.value)
