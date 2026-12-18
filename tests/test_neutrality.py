"""SPEC v2 §7 中性掃碼（防衛縱深，启发式）：chat ID 形態∕域名詞零入庫。

白名單＝tests/fixtures/（假 ID 反例專用）。知限：启发式，非主保證（主防線＝RoutingConfig）。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ID_SHAPE = re.compile(r"-100\d{10,}")
# 詞以拼接構成，避免本檔自我命中
SITE_WORDS = re.compile(r"|".join([
    "5" + "91" + r"\.com", "sinyi" + r"\.com\.tw", "sino" + "trade",
    "house" + r"\.com"]), re.I)
SKIP = {".git", "__pycache__", ".venv"}


def test_repo_neutral():
    hits = []
    for p in ROOT.rglob("*"):
        if not p.is_file() or any(part in SKIP for part in p.parts):
            continue
        if p.suffix not in (".py", ".md", ".yaml", ".yml", ".json", ".toml"):
            continue
        rel = p.relative_to(ROOT)
        if rel.parts and rel.parts[0] == "tests" and "fixtures" in rel.parts:
            continue  # 反例 fixture 准假 ID
        text = p.read_text(encoding="utf-8", errors="ignore")
        for m in ID_SHAPE.finditer(text):
            hits.append(f"{rel}: ID 形態 {m.group()!r}")
        for m in SITE_WORDS.finditer(text):
            hits.append(f"{rel}: 域名詞 {m.group()!r}")
    assert not hits, "\n".join(hits)
