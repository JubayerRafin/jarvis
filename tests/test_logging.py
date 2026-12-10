import json
import logging

from jarvis.logging_setup import REDACTED, JsonFormatter, Redactor


def test_redacts_env_secrets_and_patterns(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:AAH-supersecretvalue-xxxxxxxxxxxxxxx")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-shaped-like-a-key-but-secret")
    r = Redactor()
    text = ("url https://api.telegram.org/bot123456789:AAH-supersecretvalue-xxxxxxxxxxxxxxx/getUpdates "
            "key not-shaped-like-a-key-but-secret other sk-ant-api03-abcdefghijklmnop")
    out = r(text)
    assert "supersecret" not in out and "not-shaped" not in out and "sk-ant-" not in out
    assert out.count(REDACTED) == 3


def test_json_lines_include_task_fields_and_are_redacted():
    formatter = JsonFormatter(Redactor(["s3cr3t-value-123"]))
    record = logging.makeLogRecord({"msg": "calling with s3cr3t-value-123", "levelname": "INFO",
                                    "name": "t", "task_id": 7, "agent": "general", "cost_usd": 0.01})
    line = json.loads(formatter.format(record))
    assert line["task_id"] == 7 and line["agent"] == "general" and line["cost_usd"] == 0.01
    assert "s3cr3t" not in line["msg"]
