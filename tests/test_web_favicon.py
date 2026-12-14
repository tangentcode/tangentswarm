"""The swarm status page favicon (#598): the blue Tangent Swarm bee.

The files are in web/public/ (Vite copies them to the build root and adds the base to the
paths in web/index.html). The tab icon is the head crop (SVG, plus a 32x32 PNG fallback);
the 180x180 apple-touch-icon is the full bee. No network and no node: these checks read
the committed files.
"""
import re
import struct
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / 'web'
PUBLIC = WEB / 'public'
SVG = '{http://www.w3.org/2000/svg}'


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.in_head = False

    def handle_starttag(self, tag, attrs):
        if tag == 'head':
            self.in_head = True
        elif tag == 'link' and self.in_head:
            self.links.append(dict(attrs))

    def handle_endtag(self, tag):
        if tag == 'head':
            self.in_head = False


def head_links():
    p = Links()
    p.feed((WEB / 'index.html').read_text())
    return p.links


def png_info(path):
    """(width, height, color type) from the IHDR chunk."""
    data = path.read_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n', f'{path.name} is not a PNG'
    assert data[12:16] == b'IHDR'
    w, h, _depth, ctype = struct.unpack('>IIBB', data[16:26])
    return w, h, ctype


def test_index_links_each_icon_once_with_a_root_relative_path():
    links = head_links()
    want = {
        ('icon', 'image/svg+xml', None, '/favicon.svg'),
        ('icon', 'image/png', '32x32', '/favicon-32.png'),
        ('apple-touch-icon', None, '180x180', '/apple-touch-icon.png'),
    }
    got = [(l.get('rel'), l.get('type'), l.get('sizes'), l.get('href')) for l in links
           if 'icon' in (l.get('rel') or '')]
    assert sorted(got, key=str) == sorted(want, key=str)
    # a root-relative href gets the build's base (/status/ or /); a relative one would not
    for _rel, _type, _sizes, href in got:
        assert href.startswith('/') and not href.startswith('//')


def test_every_linked_icon_is_committed_under_public():
    for link in head_links():
        if 'icon' in (link.get('rel') or ''):
            assert (PUBLIC / link['href'].lstrip('/')).is_file(), link['href']


def test_png_fallback_is_32x32_with_alpha():
    w, h, ctype = png_info(PUBLIC / 'favicon-32.png')
    assert (w, h) == (32, 32)
    assert ctype == 6  # RGBA: the head sits on a transparent tab background


def test_touch_icon_is_180x180():
    w, h, _ctype = png_info(PUBLIC / 'apple-touch-icon.png')
    assert (w, h) == (180, 180)


def test_svg_is_a_square_self_contained_crop():
    text = (PUBLIC / 'favicon.svg').read_text()
    root = ET.fromstring(text)
    assert root.tag == f'{SVG}svg'
    x, y, w, h = (float(v) for v in root.get('viewBox').split())
    assert w == h > 0, 'the tab icon must be square'
    # a crop of the 1024x1024 art, not the whole bee (that turns into a blob at 16 px)
    assert w < 1024 and (x, y) != (0, 0)
    # the head is clipped out of the art, so the hands and wings do not intrude
    clips = root.findall(f'.//{SVG}clipPath')
    assert clips and root.find(f'.//{SVG}g[@clip-path]') is not None
    # no outside fetches, no script: a favicon must load on its own
    assert not re.search(r'(?:href|src)\s*=\s*["\'](?:https?:)?//', text)
    assert '<script' not in text.lower()
    # the 1024x1024 white background square of the trace is gone: a transparent tab icon
    assert 'C337.92 0 675.84 0 1024 0' not in text
