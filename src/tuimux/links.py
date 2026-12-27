"""Finding the links in a pane's text, so the dashboard can open them locally."""

import re

# A URL runs to the next space or quote/angle bracket; trailing punctuation and
# unbalanced closers are trimmed afterwards (they belong to the prose, not the link).
_URL = re.compile(r"""(?:https?://|ftp://|mailto:)[^\s<>"'`]+""", re.IGNORECASE)
_TRAILING = ".,;:!?*_"
_PAIRS = {")": "(", "]": "[", "}": "{"}


def _trim(url):
    """Drop trailing prose punctuation and closers with no opener in the URL."""
    while url:
        last = url[-1]
        if last in _TRAILING:
            url = url[:-1]
        elif last in _PAIRS and url.count(last) > url.count(_PAIRS[last]):
            url = url[:-1]
        else:
            break
    return url


def find_urls(text):
    """List the distinct links in a block of terminal text, newest first.

    Parameters
    ----------
    text : str
        A captured pane, with wrapped lines already joined.

    Returns
    -------
    list of str
        ``http(s)``, ``ftp`` and ``mailto`` links; the one nearest the bottom of
        the pane comes first. Duplicates keep their most recent position.
    """
    found = []
    for match in _URL.finditer(text or ""):
        url = _trim(match.group(0))
        if len(url) > len("http://"):
            found.append(url)
    seen, out = set(), []
    for url in reversed(found):
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out
