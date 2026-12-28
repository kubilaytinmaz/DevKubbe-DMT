# SPDX-License-Identifier: MIT
# Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors
"""Terminal'de açılabilen programlar: kabuklar, tanınan yapay zeka araçları ve kullanıcının eklediği araçlar.

Bir araç "kullanılabilir" yalnız çalıştırılabilir dosyası gerçekten bulunduysa sayılır (kural 6: ölçülmeyen şey uygun
gösterilmez). Kurulum önerisi yalnız gösterilir; DevKubbe hiçbir aracı kendiliğinden kurmaz.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

CUSTOM_PREFIX = "ozel:"
_TOKEN = re.compile(r'"([^"]*)"|(\S+)')


@dataclass(frozen=True)
class ToolSpec:
    id: str
    label: str
    kind: str                       # "ai" | "shell" | "custom"
    commands: tuple[str, ...]       # PATH'te aranacak adlar (ilk bulunan)
    args: tuple[str, ...] = ()
    hint: str = ""                  # kurulu değilse gösterilen kurulum önerisi
    description: str = ""
    extra_paths: tuple[str, ...] = field(default=())


AI_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("claude", "Claude Code", "ai", ("claude",), hint="npm install -g @anthropic-ai/claude-code",
             description="Anthropic'in komut satırı kodlama asistanı"),
    ToolSpec("codex", "Codex CLI", "ai", ("codex",), hint="npm install -g @openai/codex",
             description="OpenAI'ın komut satırı kodlama asistanı"),
    ToolSpec("gemini", "Gemini CLI", "ai", ("gemini",), hint="npm install -g @google/gemini-cli",
             description="Google'ın komut satırı yapay zeka aracı"),
    ToolSpec("opencode", "OpenCode", "ai", ("opencode",), hint="npm install -g opencode-ai",
             description="Açık kaynak, sağlayıcıdan bağımsız kodlama asistanı"),
    ToolSpec("qwen", "Qwen Code", "ai", ("qwen",), hint="npm install -g @qwen-code/qwen-code",
             description="Qwen modelleriyle çalışan komut satırı asistanı"),
    ToolSpec("copilot", "GitHub Copilot", "ai", ("copilot",), hint="npm install -g @github/copilot",
             description="GitHub Copilot komut satırı asistanı"),
    ToolSpec("amp", "Amp", "ai", ("amp",), hint="npm install -g @sourcegraph/amp",
             description="Sourcegraph'ın kodlama asistanı"),
    ToolSpec("aider", "Aider", "ai", ("aider",), hint="python -m pip install aider-install",
             description="Git ile çalışan çift programlama asistanı"),
)

_GIT_BASH_PATHS = (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe")


def shell_tools() -> list[ToolSpec]:
    """Bu bilgisayarda bulunabilecek kabuklar (PowerShell 7 varsa o, yoksa Windows PowerShell)."""
    powershell7 = ToolSpec("pwsh", "PowerShell 7", "shell", ("pwsh",), ("-NoLogo",), description="PowerShell 7+")
    if os.name != "nt":
        shells = [
            ToolSpec("bash", "Bash", "shell", ("bash",), ("-l",), description="GNU Bash"),
            ToolSpec("zsh", "Zsh", "shell", ("zsh",), ("-l",), description="Z shell"),
            ToolSpec("fish", "Fish", "shell", ("fish",), ("-l",), description="Friendly interactive shell"),
            ToolSpec("sh", "sh", "shell", ("sh",), description="POSIX shell"),
            powershell7,
        ]
        preferred = Path(os.environ.get("SHELL", "")).name
        return sorted(shells, key=lambda shell: shell.id != preferred)
    return [
        powershell7,
        ToolSpec("powershell", "PowerShell", "shell", ("powershell",), ("-NoLogo",),
                 description="Windows PowerShell 5"),
        ToolSpec("cmd", "Komut İstemi", "shell", ("cmd",), description="cmd.exe"),
        ToolSpec("gitbash", "Git Bash", "shell", ("bash",), ("--login", "-i"), description="Git for Windows bash",
                 extra_paths=_GIT_BASH_PATHS),
        ToolSpec("wsl", "WSL", "shell", ("wsl",), description="Windows Subsystem for Linux"),
    ]


def split_command_line(text: str) -> list[str]:
    """`komut "tırnaklı arg" arg` → bağımsız değişkenler (çift tırnak desteklenir)."""
    return [a or b for a, b in _TOKEN.findall(text)]


def resolve_exe(name: str, extra_paths: tuple[str, ...] = ()) -> str | None:
    """PATH'te (PATHEXT ile: .exe/.cmd/.bat) ya da bilinen konumlarda çalıştırılabilir dosyayı bulur."""
    found = shutil.which(name)
    if found:
        # Git Bash: PATH'teki `bash` çoğu zaman WSL'in System32\bash.exe'sidir; Git'inkini tercih et.
        if name == "bash" and extra_paths and "system32" in found.lower():
            for p in extra_paths:
                if Path(p).is_file():
                    return p
        return found
    for p in extra_paths:
        if Path(p).is_file():
            return p
    if os.path.isabs(name) and Path(name).is_file():
        return name
    return None


def build_argv(exe: str, args: tuple[str, ...] | list[str]) -> list[str]:
    """`.cmd`/`.bat` dosyaları (npm ile kurulan araçlar) doğrudan çalıştırılamaz; cmd.exe üzerinden başlatılır."""
    if exe.lower().endswith((".cmd", ".bat")):
        # Tırnaklanacak bir bağımsız değişken varsa cmd.exe satırın ilk ve son tırnağını atar, komut bozulur; satır
        # `call` ile başlayınca tırnaklar yerinde kalır.
        call = ["call"] if any(not a or " " in a or "	" in a for a in args) else []
        return ["cmd.exe", "/d", "/c", *call, exe, *args]
    return [exe, *args]


def label_id(label: str) -> str:
    return CUSTOM_PREFIX + label
