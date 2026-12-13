from pathlib import Path
import json
import re

from .publish import render


def test_standalone_html_only_includes_requested_records(tmp_path: Path):
    model = {"label": "</script><script>forbidden()</script>"}
    output = tmp_path/"view.html"
    render(model, output)
    text = output.read_text(encoding="utf-8")
    match = re.search(r'<script id="data" type="application/json">(.*?)</script>', text)
    assert match and json.loads(match[1]) == model
    assert "src=" not in text and "<script>forbidden()" not in text
