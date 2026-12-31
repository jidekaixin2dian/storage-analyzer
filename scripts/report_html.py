"""Serialize report data safely inside the HTML template's script element."""
import json
import re
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / 'assets'


def _script_json(value):
    # JSON quoting alone does not stop the HTML parser from closing <script>.
    # Escape HTML metacharacters and JS line separators without changing data.
    blob = json.dumps(value, ensure_ascii=False)
    for char, escaped in (("<", "\\u003c"), (">", "\\u003e"),
                          ("&", "\\u0026"), ("\u2028", "\\u2028"),
                          ("\u2029", "\\u2029")):
        blob = blob.replace(char, escaped)
    # Filesystem names can contain a lone surrogate on some volumes.
    return blob.encode('utf-8', errors='backslashreplace').decode('utf-8')


def render_report(template, data, delete_config=None):
    if delete_config is None:
        # The offline document has no service or actionable confirmation UI.
        template = re.sub(r'<dialog id="action-confirm"[^>]*>.*?</dialog>', '', template,
                          count=1, flags=re.DOTALL)
    # Ship one offline HTML file. Do this before substituting any report data.
    for suffix in ('css', 'js'):
        marker = '/*__TRACKING_%s__*/' % suffix.upper()
        if marker in template:
            source = (ASSETS / ('tracking.' + suffix)).read_text(encoding='utf-8')
            template = template.replace(marker, source)
    values = {"__REPORT_DATA__": _script_json(data),
              "__DELETE_CONFIG__": _script_json(delete_config)}
    # Substitute only template markers, never marker-like text in user data.
    return re.sub(r"__REPORT_DATA__|__DELETE_CONFIG__",
                  lambda match: values[match.group()], template)
