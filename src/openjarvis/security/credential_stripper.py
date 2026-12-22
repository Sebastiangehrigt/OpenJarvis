from __future__ import annotations

import re
from typing import List, Tuple

_CREDENTIAL_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("api_key", re.compile(r"sk-[a-zA-Z0-9_-]{20,}")),
    ("aws_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_token", re.compile(r"ghp_[a-zA-Z0-9]{36}")),
    ("github_token", re.compile(r"gho_[a-zA-Z0-9]{36}")),
    ("slack_token", re.compile(r"xoxb-[0-9A-Za-z\-]+")),
    ("bearer_token", re.compile(r"Bearer\s+[a-zA-Z0-9_\-.]{20,}")),
    # GitHub fine-grained PATs and app/user/refresh tokens (backup repo token).
    ("github_token", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("github_token", re.compile(r"gh[sur]_[A-Za-z0-9]{36,}")),
    # Google API keys (Gemini / AI Studio).
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    # Telegram Bot API: tokens embedded in request URLs (any token shape) and
    # bare bot tokens ("<bot id>:<secret>").
    ("telegram_token", re.compile(r"(?<=/bot)[^/\s\"']+(?=/)")),
    ("telegram_token", re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{30,}")),
    # Basic auth headers and credentials in URLs (scheme://user:pass@host).
    ("basic_auth", re.compile(r"Basic\s+[A-Za-z0-9+/=]{12,}")),
    ("url_credentials", re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")),
    # key=value / "key": "value" pairs with secret-looking names, e.g. URL
    # query strings or serialized config.  Only the value is replaced.
    (
        "secret_param",
        re.compile(
            r"(?i)((?:^|[?&\s,;{(\"'])"
            r"(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|"
            r"client[_-]?secret|token|secret|password|passwd|appid)"
            r"[\"']?\s*[=:]\s*[\"']?)"
            r"([^\s&\"',;})]{4,})"
        ),
    ),
]

# Personal data that is useful to mask in logs without losing the diagnostic
# value of the line: keep the first character and the domain of an e-mail.
_EMAIL = re.compile(
    r"\b([A-Za-z0-9])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b"
)


class CredentialStripper:
    """Redacts credentials from text using compiled regex patterns."""

    def __init__(self) -> None:
        self._patterns = _CREDENTIAL_PATTERNS

    def strip(self, text: str) -> str:
        for label, pattern in self._patterns:
            if pattern.groups == 2:
                # Keep the key name, replace only the value.
                text = pattern.sub(rf"\g<1>[REDACTED:{label}]", text)
            else:
                text = pattern.sub(f"[REDACTED:{label}]", text)
        return text

    def strip_personal(self, text: str) -> str:
        """Credentials plus masking of personal data (e-mail addresses)."""
        return _EMAIL.sub(r"\1***@\2", self.strip(text))


def wrap_tool_output(tool_name: str, content: str, success: bool = True) -> str:
    status = "success" if success else "error"
    header = f'<tool_result name="{tool_name}" status="{status}">'
    return f"{header}\n{content}\n</tool_result>"
