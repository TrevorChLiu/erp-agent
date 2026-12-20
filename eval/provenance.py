"""运行清单要记的出处：代码版本、DeerFlow 版本、配置指纹（spec 9.5、9.6）。"""

import hashlib
import subprocess
from importlib.util import find_spec
from pathlib import Path

from deerflow_config.home import REPO, SKILL


def CONFIG_FILES():  # noqa: N802 - 每次调用重新列出，新增的提示词文件也算进去
    """影响 agent 行为的全部配置：SKILL.md、提示词、政策文档和生成配置的代码。"""
    fixed = [REPO / "skills" / SKILL / "SKILL.md", REPO / "erp_core" / "policy_rag" / "policy.md"]
    fixed += [REPO / "deerflow_config" / name for name in ("home.py", "deepseek.py")]
    return fixed + sorted((REPO / "deerflow_config" / "prompts").rglob("*.md"))


def fingerprint(files=None):
    digest = hashlib.sha256()
    for path in files or CONFIG_FILES():
        digest.update(Path(path).name.encode() + b"\0" + Path(path).read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def git(*command, cwd=REPO):
    done = subprocess.run(["git", *command], cwd=cwd, capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def deerflow_commit():
    spec = find_spec("deerflow")
    return git("rev-parse", "HEAD", cwd=Path(spec.origin).parent) if spec and spec.origin else None
