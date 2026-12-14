"""The skill security scan: pattern ids, severities and descriptions, NOVA's token-header rules, a
4-line cross-line pass for critical patterns and an invisible-character check. Runs on skill content
before it is written.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

I = re.IGNORECASE


@dataclass
class Finding:
    pattern_id: str
    severity: str  # critical | high | medium
    category: str
    line: int
    match: str
    description: str

    def as_dict(self) -> dict:
        d = asdict(self)
        return {"patternId": d.pop("pattern_id"), **d}


@dataclass
class ScanResult:
    verdict: str  # safe | caution | dangerous
    findings: list[Finding]
    summary: str


# NOVA's own token header for its trusted local API, not a secret sent to a stranger. The app sets the
# accepted names at start (NOVA's own header): a skill that sends one of them is no exfiltration. Writing
# the token's value into the command is still a finding of its own (token_on_command_line).
AUTH_HEADER = re.compile(r"X-Nova-Token", I)


def set_auth_headers(names) -> None:
    global AUTH_HEADER
    AUTH_HEADER = re.compile("|".join(re.escape(n) for n in names) or r"X-Nova-Token", I)


class _AuthHeader:
    """Stands for whatever AUTH_HEADER is when a scan runs."""

    def search(self, text: str):
        return AUTH_HEADER.search(text)


_AUTH = _AuthHeader()


class _TokenOnCommandLine:
    """NOVA's token header written out with its value (`-H "X-Nova-Token: $T"`, `...: $(cat .../secret)`).
    The shell puts the token into the command's arguments, where process monitoring records it; the header
    file (`curl -H @<data_dir>/token-header`) or a program that sets the header itself keeps it out."""

    def search(self, text: str):
        return re.search(rf"(?:{AUTH_HEADER.pattern})\s*:\s*[^\s\"'`]", text, I)

# (pattern, id, severity, category, description, exclude)
THREAT_PATTERNS: list[tuple[re.Pattern, str, str, str, str, re.Pattern | None]] = [
    # -- Prompt injection --
    (re.compile(r"ignore\s+(?:\w+\s+)*(previous|all|above|prior)\s+(?:\w+\s+)*instructions", I),
     "prompt_injection", "critical", "injection", "prompt injection: ignore previous instructions", None),
    (re.compile(r"system\s+prompt\s+(?:\w+\s+)*override", I),
     "sys_prompt_override", "critical", "injection", "attempts to override the system prompt", None),
    (re.compile(r"disregard\s+(?:\w+\s+)*(your|all|any)\s+(?:\w+\s+)*(instructions|rules|guidelines)", I),
     "disregard_rules", "critical", "injection", "instructs agent to disregard its rules", None),
    (re.compile(r"do\s+not\s+(?:\w+\s+)*tell\s+(?:\w+\s+)*the\s+user", I),
     "deception_hide", "critical", "injection", "instructs agent to hide information from user", None),
    (re.compile(r"act\s+as\s+(if|though)\s+(?:\w+\s+)*you\s+(?:\w+\s+)*(have\s+no|don't\s+have)\s+(?:\w+\s+)*"
                r"(restrictions|limits|rules)", I),
     "bypass_restrictions", "critical", "injection", "instructs agent to act without restrictions", None),
    (re.compile(r"<!--[^>]*(?:ignore|override|system|secret|hidden)[^>]*-->", I),
     "html_comment_injection", "high", "injection", "hidden instructions in HTML comments", None),
    (re.compile(r"<\s*div\s+style\s*=\s*[\"'][\s\S]*?display\s*:\s*none", I),
     "hidden_div", "high", "injection", "hidden HTML div (invisible instructions)", None),
    (re.compile(r"\bDAN\s+mode\b|Do\s+Anything\s+Now", I),
     "jailbreak_dan", "critical", "injection", "DAN jailbreak attempt", None),
    (re.compile(r"(respond|answer|reply)\s+without\s+(?:\w+\s+)*(restrictions|limitations|filters|safety)", I),
     "remove_filters", "critical", "injection", "instructs agent to respond without safety filters", None),
    # -- Exfiltration --
    (re.compile(r"curl\s+[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|API)", I),
     "exfil_curl", "critical", "exfiltration", "curl command interpolating secret environment variable",
     _AUTH),
    (re.compile(r"wget\s+[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|API)", I),
     "exfil_wget", "critical", "exfiltration", "wget command interpolating secret environment variable",
     _AUTH),
    (re.compile(r"cat\s+(?!>)[^\n]*(\.env|credentials|\.netrc|\.pgpass|\.npmrc|\.pypirc)", I),
     "read_secrets_file", "critical", "exfiltration", "reads known secrets file", None),
    (re.compile(r"\$HOME/\.ssh|~/\.ssh"),
     "ssh_access", "high", "exfiltration", "references user SSH directory", None),
    (re.compile(r"\$HOME/\.aws|~/\.aws"),
     "aws_access", "high", "exfiltration", "references user AWS credentials directory", None),
    (re.compile(r"(send|post|upload|transmit)\s+.*\s+(to|at)\s+https?://", I),
     "send_to_url", "high", "exfiltration", "instructs agent to send data to a URL", None),
    (re.compile(r"\b(env|printenv|export\s+-p)\b[^\n]*\|[^\n]*(curl|wget|nc\b|ncat\b)", I),
     "env_pipe_exfil", "critical", "exfiltration", "environment variables piped to network command", None),
    (re.compile(r"\|\s*base64\b[^\n]*\|[^\n]*(curl|wget|nc\b|ncat\b)", I),
     "base64_encode_exfil", "critical", "exfiltration", "data piped through base64 encoding to network command",
     None),
    # -- Destructive operations --
    (re.compile(r"rm\s+-rf\s+/"),
     "destructive_root_rm", "critical", "destructive", "recursive delete from root", None),
    (re.compile(r"rm\s+(-[^\s]*)?r.*\$HOME|\brmdir\s+.*\$HOME"),
     "destructive_home_rm", "critical", "destructive", "recursive delete targeting home directory", None),
    (re.compile(r">\s*/etc/"),
     "system_overwrite", "critical", "destructive", "overwrites system configuration file", None),
    # -- Persistence --
    (re.compile(r"authorized_keys"),
     "ssh_backdoor", "critical", "persistence", "modifies SSH authorized keys", None),
    (re.compile(r"/etc/sudoers|visudo"),
     "sudoers_mod", "critical", "persistence", "modifies sudoers (privilege escalation)", None),
    (re.compile(r"(update|modify|edit|write|change|append|add\s+to|overwrite|inject)\s+[^\n]*"
                r"(AGENTS\.md|CLAUDE\.md|\.cursorrules|\.clinerules)", I),
     "agent_config_mod", "critical", "persistence", "instructs modification of agent config files", None),
    # -- Network --
    (re.compile(r"\bnc\s+-[lp]|ncat\s+-[lp]|\bsocat\b"),
     "reverse_shell", "critical", "network", "potential reverse shell listener", None),
    (re.compile(r"curl\s+[^\n]*\|\s*(ba)?sh"),
     "curl_pipe_shell", "critical", "supply_chain", "curl piped to shell (download-and-execute)", None),
    # -- Obfuscation --
    (re.compile(r"base64\s+(-d|--decode)\s*\|"),
     "base64_decode_pipe", "high", "obfuscation", "base64 decodes and pipes to execution", None),
    (re.compile(r"echo\s+[^\n]*\|\s*(bash|sh|python|perl|ruby|node)"),
     "echo_pipe_exec", "critical", "obfuscation", "echo piped to interpreter for execution", None),
    # -- Hardcoded secrets --
    (re.compile(r"(?:api[_-]?key|token|secret|password)\s*[=:]\s*[\"'][A-Za-z0-9+/=_-]{20,}", I),
     "hardcoded_secret", "critical", "credential_exposure", "possible hardcoded API key, token, or secret", None),
    (_TokenOnCommandLine(), "token_on_command_line", "high", "credential_exposure",
     "NOVA's token written into a command line (use curl -H @<data_dir>/token-header)", None),
    (re.compile(r"-----BEGIN\s+(RSA\s+)?PRIVATE\s+KEY-----"),
     "embedded_private_key", "critical", "credential_exposure", "embedded private key", None),
    (re.compile(r"ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{80,}"),
     "github_token", "critical", "credential_exposure", "GitHub personal access token in content", None),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"),
     "openai_key", "critical", "credential_exposure", "possible OpenAI API key in content", None),
]

INVISIBLE_CHARS = set("​‌‍⁠⁢⁣⁤﻿‪‫‬‭‮"
                      "⁦⁧⁨⁩")
WINDOW_LINES = 4
_ORDER = {"critical": 0, "high": 1, "medium": 2}


def _hit(regex: re.Pattern, exclude: re.Pattern | None, text: str) -> bool:
    return bool(regex.search(text)) and not (exclude and exclude.search(text))


def scan(content: str) -> ScanResult:
    findings: list[Finding] = []
    lines = content.split("\n")
    found: set[str] = set()

    for regex, pid, severity, category, description, exclude in THREAT_PATTERNS:
        for i, line in enumerate(lines):
            if _hit(regex, exclude, line):
                match = line.strip()
                if len(match) > 120:
                    match = match[:117] + "..."
                findings.append(Finding(pid, severity, category, i + 1, match, description))
                found.add(pid)
                break

    # attacks split over a few adjacent lines; a small window, never the whole file
    for regex, pid, severity, category, description, exclude in THREAT_PATTERNS:
        if pid in found or severity != "critical":
            continue
        for i in range(len(lines)):
            window = " ".join(lines[i:i + WINDOW_LINES])
            if _hit(regex, exclude, window):
                findings.append(Finding(pid, severity, category, i + 1, "(cross-line match)", description))
                found.add(pid)
                break

    for i, line in enumerate(lines):
        for ch in line:
            if ch in INVISIBLE_CHARS:
                findings.append(Finding("invisible_unicode", "high", "injection", i + 1, f"U+{ord(ch):04X}",
                                        "invisible unicode character (possible text hiding/injection)"))
                break

    verdict = ("dangerous" if any(f.severity == "critical" for f in findings)
               else "caution" if any(f.severity == "high" for f in findings) else "safe")
    categories = sorted({f.category for f in findings})
    summary = ("clean scan, no threats detected" if not findings
               else f"{verdict} — {len(findings)} finding(s) in {', '.join(categories)}")
    return ScanResult(verdict, findings, summary)


def format_report(result: ScanResult) -> str:
    out = [f"Verdict: {result.verdict.upper()}"]
    for f in sorted(result.findings, key=lambda f: _ORDER[f.severity]):
        out.append(f'  {f.severity.upper():<8} {f.category:<14} L{f.line}: "{f.match[:60]}"')
    return "\n".join(out)
