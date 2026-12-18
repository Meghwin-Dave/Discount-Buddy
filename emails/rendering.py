"""Campaign bodies: Markdown written in admin -> sanitised HTML (and plain text)."""
import html
import re

import bleach
import markdown

ALLOWED_TAGS = [
    "p", "br", "strong", "b", "em", "i", "u", "a", "ul", "ol", "li", "h1", "h2", "h3", "h4",
    "blockquote", "hr", "img", "table", "thead", "tbody", "tr", "th", "td", "code", "pre", "span",
]
ALLOWED_ATTRIBUTES = {"a": ["href", "title"], "img": ["src", "alt", "width", "height"], "*": []}
ALLOWED_PROTOCOLS = ["http", "https", "mailto", "tel"]

MERGE_FIELD_RE = re.compile(r"{{\s*(first_name|restaurant_name)\s*}}")


def apply_merge_fields(text: str, merge: dict, *, escape: bool) -> str:
    def sub(match):
        value = (merge.get(match.group(1)) or "").strip() or "there"
        return html.escape(value) if escape else value

    return MERGE_FIELD_RE.sub(sub, text or "")


def render_campaign_body(body_markdown: str, merge: dict, *, as_text: bool = False) -> str:
    if as_text:
        return apply_merge_fields(body_markdown, merge, escape=False)
    raw_html = markdown.markdown(body_markdown or "", extensions=["extra", "sane_lists"])
    clean = bleach.clean(
        raw_html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, protocols=ALLOWED_PROTOCOLS, strip=True
    )
    # Merge after sanitising so a name can never inject markup.
    return apply_merge_fields(clean, merge, escape=True)
