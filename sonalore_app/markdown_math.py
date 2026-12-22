"""Locate Markdown math without touching code examples or HTML."""
import re
from collections.abc import Iterator


_MATH_MARKDOWN_TOKEN_RE = re.compile(
    # Protect code blocks, including common list/blockquote containers.
    r"(?P<fence>^[ \t>]*(?:(?:[-+*]|\d+[.)])[ \t]+)?(?P<marker>`{3,}|~{3,})[^\n]*(?:\n|$))"
    r"|(?P<indent>^(?: {0,3}>[ \t]?)*(?: {4,}|\t)[^\n]*(?:\n|$))"
    r"|(?P<html><!--[\s\S]*?(?:-->|$)|<(?:pre|code|script|style|textarea)\b[^>]*>[\s\S]*?(?:</(?:pre|code|script|style|textarea)\s*>|$)|<[^>\n]+>)"
    r"|(?P<math>\$\$[\s\S]*?\$\$|\$(?:\\.|[^$\n])+\$|\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\])"
    r"|(?P<escape>\\.)|(?P<ticks>`+)"
    r"|(?P<bold>\*\*(?P<bold_text>[^*\n]+?)\*\*)",
    re.M | re.I,
)


def markdown_math_tokens(source: str) -> Iterator[tuple[re.Match[str], int]]:
    """Yield each token and its end, including any matching code delimiter."""
    cursor = 0
    while match := _MATH_MARKDOWN_TOKEN_RE.search(source, cursor):
        cursor = match.end()
        if marker := match.group('marker'):
            closing = re.compile(r'^[ \t>]*' + re.escape(marker[0]) + '{' + str(len(marker)) + r',}[ \t]*(?:\n|$)', re.M)
        elif ticks := match.group('ticks'):
            # Spans can contain shorter backtick runs and multiple lines.
            closing = re.compile(r'(?<!`)' + re.escape(ticks) + r'(?!`)')
        else:
            yield match, cursor
            continue
        close = closing.search(source, cursor)
        if not close:
            return  # Preserve the remainder verbatim.
        cursor = close.end()
        yield match, cursor
