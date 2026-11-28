"""
A small, safe subset of Markdown for news posts.

Everything is HTML escaped first, then only these are turned back into markup:

    ## Heading / ### Smaller heading
    **bold**, *italic* or _italic_, `inline code`
    [link text](https://example.com) - http, https and relative links only
    ![alt text](/static/img/picture.png) - http, https or /static images only
    - bullet or * bullet lists, 1. numbered lists
    > block quotes
    paragraphs, separated by a blank line

Nothing a writer types can produce a tag or attribute that isn't on that list,
so the output can be put straight into a page.
"""

import html
import re

_MAX_QUOTE_DEPTH = 3

_HEADING_RE = re.compile(r'^(#{2,3})\s+(.+?)\s*#*\s*$')
_BULLET_RE = re.compile(r'^\s*[-*+]\s+(.*)$')
_NUMBERED_RE = re.compile(r'^\s*\d{1,9}[.)]\s+(.*)$')
_QUOTE_RE = re.compile(r'^\s*&gt;\s?(.*)$')

_CODE_RE = re.compile(r'`([^`\n]+)`')
_IMAGE_RE = re.compile(r'!\[([^\]\n]*)\]\(\s*([^()\s]+)\s*\)')
_LINK_RE = re.compile(r'\[([^\]\n]+)\]\(\s*([^()\s]+)\s*\)')
_BOLD_RE = re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__')
_ITALIC_RE = re.compile(r'\*(?=\S)(.+?)(?<=\S)\*|(?<![\w])_(?=\S)(.+?)(?<=\S)_(?![\w])')
_PLACEHOLDER_RE = re.compile('\x00(\\d+)\x00')

_SCHEME_RE = re.compile(r'^([a-zA-Z][a-zA-Z0-9+.\-]*):')


def is_safe_link(url):
    """Links may be http, https or relative to this site."""
    if not url or any(ord(c) < 0x21 or c in '\\<>"\'`' for c in url):
        return False

    if url.startswith('//'):
        # protocol relative, that's another site:
        return False

    scheme = _SCHEME_RE.match(url)
    if scheme:
        return scheme.group(1).lower() in ('http', 'https')

    # relative, any ":" must come after a path, query or fragment begins:
    return True


def is_safe_image(url):
    """Images may come from http or https, or this site's /static folder."""
    if not is_safe_link(url):
        return False

    lower = url.lower()
    if lower.startswith(('http://', 'https://')):
        return len(url) > len('https://')

    return url.startswith('/static/') and '/../' not in url and not url.endswith('/..')


def render(text):
    """Renders a news post's markup as safe HTML."""
    text = (text or '').replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '')
    return '\n'.join(_render_blocks(html.escape(text, quote=True).split('\n'), 0))


def _render_blocks(lines, depth):
    blocks = []
    paragraph = []
    index = 0

    def end_paragraph():
        if paragraph:
            blocks.append('<p>%s</p>' % _render_inline('\n'.join(line.strip() for line in paragraph)))
            del paragraph[:]

    while index < len(lines):
        line = lines[index]
        if not line.strip():
            end_paragraph()
            index += 1
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            end_paragraph()
            tag = 'h%d' % len(heading.group(1))
            blocks.append('<%s>%s</%s>' % (tag, _render_inline(heading.group(2)), tag))
            index += 1
            continue

        if _QUOTE_RE.match(line):
            end_paragraph()
            quoted = []
            while index < len(lines) and _QUOTE_RE.match(lines[index]):
                quoted.append(_QUOTE_RE.match(lines[index]).group(1))
                index += 1

            if depth < _MAX_QUOTE_DEPTH:
                inner = '\n'.join(_render_blocks(quoted, depth + 1))
            else:
                inner = '<p>%s</p>' % _render_inline('\n'.join(quoted))

            blocks.append('<blockquote>\n%s\n</blockquote>' % inner)
            continue

        for pattern, tag in ((_BULLET_RE, 'ul'), (_NUMBERED_RE, 'ol')):
            if pattern.match(line):
                end_paragraph()
                items = []
                while index < len(lines) and pattern.match(lines[index]):
                    items.append('<li>%s</li>' % _render_inline(pattern.match(lines[index]).group(1).strip()))
                    index += 1

                blocks.append('<%s>\n%s\n</%s>' % (tag, '\n'.join(items), tag))
                break
        else:
            paragraph.append(line)
            index += 1

    end_paragraph()
    return blocks


def _render_inline(text):
    """
    Renders the inline markup of already escaped text. Code, images and links are
    swapped for placeholders as they're made so emphasis never reaches inside them.
    """
    placeholders = []

    def hold(markup):
        placeholders.append(markup)
        return '\x00%d\x00' % (len(placeholders) - 1)

    def code(match):
        return hold('<code>%s</code>' % match.group(1))

    def image(match):
        url = html.unescape(match.group(2))
        if not is_safe_image(url):
            return match.group(0)

        return hold('<img src="%s" alt="%s" loading="lazy">' % (html.escape(url, quote=True), match.group(1)))

    def link(match):
        url = html.unescape(match.group(2))
        if not is_safe_link(url):
            return match.group(0)

        rel = ' rel="noopener nofollow"' if url.lower().startswith(('http://', 'https://')) else ''
        return hold('<a href="%s"%s>%s</a>' % (html.escape(url, quote=True), rel, _emphasis(match.group(1))))

    text = _CODE_RE.sub(code, text)
    text = _IMAGE_RE.sub(image, text)
    text = _LINK_RE.sub(link, text)
    text = _emphasis(text)

    # placeholders can hold placeholders (code inside link text), so restore until none remain:
    while _PLACEHOLDER_RE.search(text):
        text = _PLACEHOLDER_RE.sub(lambda match: placeholders[int(match.group(1))], text)

    return text


def _emphasis(text):
    text = _BOLD_RE.sub(lambda match: '<strong>%s</strong>' % (match.group(1) or match.group(2)), text)
    return _ITALIC_RE.sub(lambda match: '<em>%s</em>' % (match.group(1) or match.group(2)), text)

