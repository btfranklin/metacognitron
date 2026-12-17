"""Bound the visible portion of a saved result without losing the saved original."""

from collections.abc import Callable

_PREVIEW = 12_000
# Under pressure, trade optional reply space for at most this many characters.
_EXCERPT = 1_024
_MORE = "\n[Read the saved result for the remaining text.]"


def fit_preview(
    text: str,
    reference: str,
    remaining: Callable[[str], int],
    reply_ceiling: int,
    minimum_reply: int,
) -> str:
    """Measure complete requests, including escaped text and other pending results."""
    prefix = f"Saved complete result: {reference}\n"

    def preview(size: int) -> str:
        return prefix + text[:size] + (_MORE if size < len(text) else "")

    high = min(len(text), _PREVIEW)
    full = preview(high)
    # Keep room for the next turn's resource notice whenever possible.
    if remaining(full) >= reply_ceiling + 256:
        return full

    # Don't let a large optional reply reserve hide the evidence needed to answer.
    low = min(high, _EXCERPT)
    excerpt = preview(low)
    room = remaining(excerpt)
    if room < reply_ceiling + 256:
        if room >= minimum_reply:
            return excerpt
        low, high = 0, low
        reserve = minimum_reply
    else:
        reserve = reply_ceiling + 256

    while low < high:
        middle = (low + high + 1) // 2
        if remaining(preview(middle)) >= reserve:
            low = middle
        else:
            high = middle - 1
    if not low and text:
        # Never send a read instruction that just points back to the unreadable result.
        return prefix + "[No preview space. Shorten working notes.]"
    return preview(low)
